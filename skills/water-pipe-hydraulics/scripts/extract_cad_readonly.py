#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""通用只读 AutoCAD (accoreconsole.exe) DWG 管网实体提取工具（v3 增强版）。

在 v2 基础上增强：
1. 新增 `--node-layer` / `--pipe-layer` / `--label-layer` / `--hh-layer` / `--gcd-layer`
   （v2 已支持，本版保留）与 `--layers-json`（从 JSON 文件一次性传入自定义图层映射）。
2. 提取结束后打印结构化摘要（各文件条数）；若 nodes.jsonl 或 pipes.jsonl 为 0 行，
   输出中文警告并打印 layer_stats.tsv 前 20 个高频图层名，指引核对图层名后加参重跑。

安全机制（完整继承 v2）：
- 强制 `/readonly` 打开原图，绝不写回或修改原 DWG；
- `.lsp` / `.scr` 以 `gbk` 写入，`stdout` 以 `utf-16-le` 解码，导出文件以 `gb18030` 读取；
- 纯原生 AutoLISP (`ssget "X"` + `entget -3`)，不调用 `vla-get-activedocument`。

导出 8 个文件：layer_counts.json、nodes.jsonl、pipes.jsonl、pipe_labels.jsonl、
stations.jsonl、households.jsonl、gcd.tsv、gcd1.tsv。
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

DEFAULT_ACAD_CANDIDATES = [
    r"C:\Program Files\Autodesk\AutoCAD 2018\accoreconsole.exe",
    r"C:\Program Files\Autodesk\AutoCAD 2019\accoreconsole.exe",
    r"C:\Program Files\Autodesk\AutoCAD 2020\accoreconsole.exe",
    r"C:\Program Files\Autodesk\AutoCAD 2021\accoreconsole.exe",
    r"C:\Program Files\Autodesk\AutoCAD 2022\accoreconsole.exe",
    r"C:\Program Files\Autodesk\AutoCAD 2023\accoreconsole.exe",
    r"C:\Program Files\Autodesk\AutoCAD 2024\accoreconsole.exe",
    r"C:\Program Files\Autodesk\AutoCAD 2025\accoreconsole.exe",
    r"C:\Program Files\Autodesk\AutoCAD 2026\accoreconsole.exe",
]

# 默认图层名（管立德出图习惯）
DEFAULT_LAYERS = {
    "node_layer": "给水节点",
    "pipe_layer": "给水主管",
    "label_layer": "给水管道线侧标注",
    "station_layer": "给水管道桩号标注",
    "hh_layer": "户数数字",
    "gcd_layer": "GCD",
    "gcd1_layer": "GCD1",
}

# --layers-json 中允许的键名（同时兼容带/不带 _layer 后缀）
LAYER_JSON_KEYS = {
    "node_layer": ("node_layer", "node"),
    "pipe_layer": ("pipe_layer", "pipe"),
    "label_layer": ("label_layer", "label", "labels"),
    "station_layer": ("station_layer", "station", "stations"),
    "hh_layer": ("hh_layer", "hh", "households"),
    "gcd_layer": ("gcd_layer", "gcd"),
    "gcd1_layer": ("gcd1_layer", "gcd1"),
}


def find_accoreconsole(explicit_exe):
    if explicit_exe:
        p = Path(explicit_exe)
        if not p.is_file():
            raise FileNotFoundError("指定的 accoreconsole.exe 不存在: %s" % p)
        return p
    which_hit = shutil.which("accoreconsole.exe")
    if which_hit:
        return Path(which_hit)
    for cand in DEFAULT_ACAD_CANDIDATES:
        p = Path(cand)
        if p.is_file():
            return p
    raise FileNotFoundError("未自动找到 accoreconsole.exe，请通过 --acad-exe 显式指定路径。")


def lisp_str(s: str) -> str:
    return s.replace("\\", "\\\\").replace('"', '\\"')


def build_autolisp(out_posix, node_layer, pipe_layer, label_layer, station_layer,
                   hh_layer, gcd_layer, gcd1_layer):
    return r"""(vl-load-com)

(defun j-esc (s / i len c res)
  (if (null s) (setq s ""))
  (if (/= (type s) 'STR) (setq s (vl-princ-to-string s)))
  (setq len (strlen s) i 1 res "")
  (while (<= i len)
    (setq c (substr s i 1))
    (cond
      ((= c "\\") (setq res (strcat res "\\\\")))
      ((= c "\"") (setq res (strcat res "\\\"")))
      ((= c "\n") (setq res (strcat res "\\n")))
      ((= c "\r") (setq res (strcat res "\\r")))
      ((= c "\t") (setq res (strcat res "\\t")))
      (T (setq res (strcat res c)))
    )
    (setq i (1+ i))
  )
  (strcat "\"" res "\"")
)

(defun tsv-clean (s / i len c res)
  (if (null s) (setq s ""))
  (if (/= (type s) 'STR) (setq s (vl-princ-to-string s)))
  (setq len (strlen s) i 1 res "")
  (while (<= i len)
    (setq c (substr s i 1))
    (cond
      ((or (= c "\t") (= c "\n") (= c "\r")) (setq res (strcat res " ")))
      (T (setq res (strcat res c)))
    )
    (setq i (1+ i))
  )
  res
)

(defun j-num (x)
  (if (numberp x) (rtos x 2 6) "null")
)

(defun get-mtext-str (dxf / s)
  (setq s "")
  (foreach p dxf
    (if (= (car p) 3) (setq s (strcat s (cdr p))))
  )
  (if (assoc 1 dxf) (setq s (strcat s (cdr (assoc 1 dxf)))))
  s
)

(defun xd-to-json (xd / items appname vals vstr first_v p code val)
  (setq items "")
  (foreach app xd
    (setq appname (car app))
    (setq vals nil)
    (foreach p (cdr app)
      (setq code (car p) val (cdr p))
      (cond
        ((= code 1002) nil)
        ((= code 1000) (setq vals (append vals (list (j-esc val)))))
        ((or (= code 1040) (= code 1070) (= code 1071))
          (setq vals (append vals (list (if (numberp val) (rtos val 2 6) (j-esc val)))))
        )
        ((= code 1010)
          (setq vals (append vals (list (strcat "[" (rtos (car val) 2 6) "," (rtos (cadr val) 2 6) "," (rtos (caddr val) 2 6) "]"))))
        )
        (T (setq vals (append vals (list (j-esc (vl-princ-to-string val))))))
      )
    )
    (if (= (length vals) 1)
      (setq vstr (car vals))
      (progn
        (setq vstr "[" first_v T)
        (foreach v vals
          (if first_v (setq first_v nil) (setq vstr (strcat vstr ",")))
          (setq vstr (strcat vstr v))
        )
        (setq vstr (strcat vstr "]"))
      )
    )
    (if (/= items "") (setq items (strcat items ",")))
    (setq items (strcat items (j-esc appname) ":" (if vstr vstr "null")))
  )
  (strcat "{" items "}")
)

(defun dump-layers (/ f ss n i ent dxf)
  (setq f (open "__OUT__/_layer_stats_raw.tsv" "w"))
  (write-line "layer\ttype" f)
  (setq ss (ssget "X"))
  (setq n (if ss (sslength ss) 0) i 0)
  (while (< i n)
    (setq ent (ssname ss i))
    (setq dxf (entget ent))
    (write-line (strcat (tsv-clean (cdr (assoc 8 dxf))) "\t" (tsv-clean (cdr (assoc 0 dxf)))) f)
    (setq i (1+ i))
  )
  (close f)
  (princ (strcat "\nTotal entities scanned: " (itoa n)))
)

(defun dump-nodes (/ f ss n i ent dxf pt xd)
  (setq f (open "__OUT__/nodes.jsonl" "w"))
  (setq ss (ssget "X" '((8 . "__NODE_LAYER__") (0 . "INSERT"))))
  (setq n (if ss (sslength ss) 0) i 0)
  (while (< i n)
    (setq ent (ssname ss i))
    (setq dxf (entget ent '("*")))
    (setq pt (cdr (assoc 10 dxf)))
    (setq xd (cdr (assoc -3 dxf)))
    (write-line
      (strcat
        "{\"handle\":" (j-esc (cdr (assoc 5 dxf)))
        ",\"block\":" (j-esc (cdr (assoc 2 dxf)))
        ",\"x\":" (j-num (car pt))
        ",\"y\":" (j-num (cadr pt))
        ",\"z\":" (j-num (if (caddr pt) (caddr pt) 0.0))
        ",\"rot\":" (j-num (cdr (assoc 50 dxf)))
        ",\"xdata\":" (if xd (xd-to-json xd) "{}")
        "}"
      )
      f
    )
    (setq i (1+ i))
  )
  (close f)
  (princ (strcat "\nNodes dumped: " (itoa n)))
)

(defun dump-pipes (/ f ss n i ent dxf len xd verts p cur_pt cur_b vstr first_v)
  (setq f (open "__OUT__/pipes.jsonl" "w"))
  (setq ss (ssget "X" '((8 . "__PIPE_LAYER__") (0 . "LWPOLYLINE"))))
  (setq n (if ss (sslength ss) 0) i 0)
  (while (< i n)
    (setq ent (ssname ss i))
    (setq dxf (entget ent '("*")))
    (setq len (vl-catch-all-apply 'vlax-curve-getDistAtParam (list ent (vlax-curve-getEndParam ent))))
    (if (vl-catch-all-error-p len) (setq len -1.0))
    (setq xd (cdr (assoc -3 dxf)))
    (setq verts nil cur_pt nil cur_b 0.0)
    (foreach p dxf
      (cond
        ((= (car p) 10)
          (if cur_pt (setq verts (append verts (list (list (car cur_pt) (cadr cur_pt) cur_b)))))
          (setq cur_pt (cdr p) cur_b 0.0)
        )
        ((= (car p) 42)
          (setq cur_b (cdr p))
        )
      )
    )
    (if cur_pt (setq verts (append verts (list (list (car cur_pt) (cadr cur_pt) cur_b)))))
    (setq vstr "[" first_v T)
    (foreach v verts
      (if first_v (setq first_v nil) (setq vstr (strcat vstr ",")))
      (setq vstr (strcat vstr "[" (j-num (car v)) "," (j-num (cadr v)) "," (j-num (caddr v)) "]"))
    )
    (setq vstr (strcat vstr "]"))
    (write-line
      (strcat
        "{\"handle\":" (j-esc (cdr (assoc 5 dxf)))
        ",\"flags\":" (itoa (if (assoc 70 dxf) (cdr (assoc 70 dxf)) 0))
        ",\"geom_len\":" (j-num len)
        ",\"vertices\":" vstr
        ",\"xdata\":" (if xd (xd-to-json xd) "{}")
        "}"
      )
      f
    )
    (setq i (1+ i))
  )
  (close f)
  (princ (strcat "\nPipes dumped: " (itoa n)))
)

(defun dump-pipe-labels (/ f ss n i ent dxf typ pt dir txt)
  (setq f (open "__OUT__/pipe_labels.jsonl" "w"))
  (setq ss (ssget "X" '((8 . "__LABEL_LAYER__"))))
  (setq n (if ss (sslength ss) 0) i 0)
  (while (< i n)
    (setq ent (ssname ss i))
    (setq dxf (entget ent '("*")))
    (setq typ (cdr (assoc 0 dxf)))
    (setq pt (cdr (assoc 10 dxf)))
    (cond
      ((or (= typ "MTEXT") (= typ "TEXT"))
        (setq dir (cdr (assoc 11 dxf)))
        (setq txt (if (= typ "MTEXT") (get-mtext-str dxf) (if (assoc 1 dxf) (cdr (assoc 1 dxf)) "")))
        (write-line
          (strcat
            "{\"handle\":" (j-esc (cdr (assoc 5 dxf)))
            ",\"type\":" (j-esc typ)
            ",\"x\":" (j-num (car pt))
            ",\"y\":" (j-num (cadr pt))
            ",\"dx\":" (j-num (if dir (car dir) (cos (if (assoc 50 dxf) (cdr (assoc 50 dxf)) 0.0))))
            ",\"dy\":" (j-num (if dir (cadr dir) (sin (if (assoc 50 dxf) (cdr (assoc 50 dxf)) 0.0))))
            ",\"rot\":" (j-num (if (assoc 50 dxf) (cdr (assoc 50 dxf)) 0.0))
            ",\"height\":" (j-num (if (assoc 40 dxf) (cdr (assoc 40 dxf)) 0.0))
            ",\"attach\":" (itoa (if (assoc 71 dxf) (cdr (assoc 71 dxf)) 0))
            ",\"tw\":" (j-num (if (assoc 42 dxf) (cdr (assoc 42 dxf)) 0.0))
            ",\"th\":" (j-num (if (assoc 43 dxf) (cdr (assoc 43 dxf)) 0.0))
            ",\"text\":" (j-esc txt)
            "}"
          )
          f
        )
      )
      ((= typ "INSERT")
        (write-line
          (strcat
            "{\"handle\":" (j-esc (cdr (assoc 5 dxf)))
            ",\"type\":\"INSERT\""
            ",\"block\":" (j-esc (cdr (assoc 2 dxf)))
            ",\"x\":" (j-num (car pt))
            ",\"y\":" (j-num (cadr pt))
            ",\"sx\":" (j-num (if (assoc 41 dxf) (cdr (assoc 41 dxf)) 1.0))
            ",\"sy\":" (j-num (if (assoc 42 dxf) (cdr (assoc 42 dxf)) 1.0))
            ",\"rot\":" (j-num (if (assoc 50 dxf) (cdr (assoc 50 dxf)) 0.0))
            "}"
          )
          f
        )
      )
      (T
        (write-line
          (strcat
            "{\"handle\":" (j-esc (cdr (assoc 5 dxf)))
            ",\"type\":" (j-esc typ)
            ",\"x\":" (if pt (j-num (car pt)) "null")
            ",\"y\":" (if pt (j-num (cadr pt)) "null")
            "}"
          )
          f
        )
      )
    )
    (setq i (1+ i))
  )
  (close f)
  (princ (strcat "\nPipe labels dumped: " (itoa n)))
)

(defun dump-stations (/ f ss n i ent dxf typ pt txt verts p vstr first_v)
  (setq f (open "__OUT__/stations.jsonl" "w"))
  (setq ss (ssget "X" '((8 . "__STATION_LAYER__"))))
  (setq n (if ss (sslength ss) 0) i 0)
  (while (< i n)
    (setq ent (ssname ss i))
    (setq dxf (entget ent '("*")))
    (setq typ (cdr (assoc 0 dxf)))
    (cond
      ((or (= typ "MTEXT") (= typ "TEXT"))
        (setq pt (cdr (assoc 10 dxf)))
        (setq txt (if (= typ "MTEXT") (get-mtext-str dxf) (if (assoc 1 dxf) (cdr (assoc 1 dxf)) "")))
        (write-line
          (strcat
            "{\"handle\":" (j-esc (cdr (assoc 5 dxf)))
            ",\"type\":" (j-esc typ)
            ",\"x\":" (j-num (car pt))
            ",\"y\":" (j-num (cadr pt))
            ",\"rot\":" (j-num (if (assoc 50 dxf) (cdr (assoc 50 dxf)) 0.0))
            ",\"text\":" (j-esc txt)
            "}"
          )
          f
        )
      )
      ((= typ "LWPOLYLINE")
        (setq verts nil)
        (foreach p dxf (if (= (car p) 10) (setq verts (append verts (list (cdr p))))))
        (setq vstr "[" first_v T)
        (foreach v verts
          (if first_v (setq first_v nil) (setq vstr (strcat vstr ",")))
          (setq vstr (strcat vstr "[" (j-num (car v)) "," (j-num (cadr v)) "]"))
        )
        (setq vstr (strcat vstr "]"))
        (write-line
          (strcat
            "{\"handle\":" (j-esc (cdr (assoc 5 dxf)))
            ",\"type\":\"LWPOLYLINE\""
            ",\"vertices\":" vstr
            "}"
          )
          f
        )
      )
    )
    (setq i (1+ i))
  )
  (close f)
  (princ (strcat "\nStations dumped: " (itoa n)))
)

(defun dump-households (/ f ss n i ent dxf typ pt pt11 txt halign valign)
  (setq f (open "__OUT__/households.jsonl" "w"))
  (setq ss (ssget "X" '((8 . "__HH_LAYER__"))))
  (setq n (if ss (sslength ss) 0) i 0)
  (while (< i n)
    (setq ent (ssname ss i))
    (setq dxf (entget ent '("*")))
    (setq typ (cdr (assoc 0 dxf)))
    (setq pt (cdr (assoc 10 dxf)))
    (setq pt11 (cdr (assoc 11 dxf)))
    (setq txt (if (= typ "MTEXT") (get-mtext-str dxf) (if (assoc 1 dxf) (cdr (assoc 1 dxf)) "")))
    (setq halign (if (assoc 72 dxf) (cdr (assoc 72 dxf)) 0))
    (setq valign (if (assoc 73 dxf) (cdr (assoc 73 dxf)) 0))
    (write-line
      (strcat
        "{\"handle\":" (j-esc (cdr (assoc 5 dxf)))
        ",\"type\":" (j-esc typ)
        ",\"x\":" (if pt (j-num (car pt)) "null")
        ",\"y\":" (if pt (j-num (cadr pt)) "null")
        ",\"x11\":" (if pt11 (j-num (car pt11)) "null")
        ",\"y11\":" (if pt11 (j-num (cadr pt11)) "null")
        ",\"halign\":" (itoa halign)
        ",\"valign\":" (itoa valign)
        ",\"rot\":" (j-num (if (assoc 50 dxf) (cdr (assoc 50 dxf)) 0.0))
        ",\"height\":" (j-num (if (assoc 40 dxf) (cdr (assoc 40 dxf)) 0.0))
        ",\"text\":" (j-esc txt)
        "}"
      )
      f
    )
    (setq i (1+ i))
  )
  (close f)
  (princ (strcat "\nHouseholds dumped: " (itoa n)))
)

(defun dump-elev-layer (layname outpath tag / f ss n i ent dxf typ pt sub sdxf attval)
  (setq f (open outpath "w"))
  (write-line "handle\ttype\tblock\tx\ty\tz\tatt_or_text" f)
  (setq ss (ssget "X" (list (cons 8 layname))))
  (setq n (if ss (sslength ss) 0) i 0)
  (while (< i n)
    (setq ent (ssname ss i))
    (setq dxf (entget ent))
    (setq typ (cdr (assoc 0 dxf)))
    (setq pt (cdr (assoc 10 dxf)))
    (setq attval "")
    (cond
      ((and (= typ "INSERT") (= (cdr (assoc 66 dxf)) 1))
        (setq sub (entnext ent))
        (while (and sub (/= (cdr (assoc 0 (setq sdxf (entget sub)))) "SEQEND"))
          (if (= (cdr (assoc 0 sdxf)) "ATTRIB")
            (setq attval (cdr (assoc 1 sdxf)))
          )
          (setq sub (entnext sub))
        )
      )
      ((= typ "MTEXT")
        (setq attval (get-mtext-str dxf))
      )
      ((= typ "TEXT")
        (setq attval (if (assoc 1 dxf) (cdr (assoc 1 dxf)) ""))
      )
    )
    (write-line
      (strcat
        (tsv-clean (cdr (assoc 5 dxf))) "\t"
        (tsv-clean typ) "\t"
        (tsv-clean (if (assoc 2 dxf) (cdr (assoc 2 dxf)) "")) "\t"
        (if pt (j-num (car pt)) "null") "\t"
        (if pt (j-num (cadr pt)) "null") "\t"
        (if pt (j-num (if (caddr pt) (caddr pt) 0.0)) "null") "\t"
        (tsv-clean attval)
      )
      f
    )
    (setq i (1+ i))
  )
  (close f)
  (princ (strcat "\n" tag " dumped: " (itoa n)))
)

(defun c:EXTRACTALL ()
  (dump-layers)
  (dump-nodes)
  (dump-pipes)
  (dump-pipe-labels)
  (dump-stations)
  (dump-households)
  (dump-elev-layer "__GCD_LAYER__" "__OUT__/gcd.tsv" "GCD")
  (dump-elev-layer "__GCD1_LAYER__" "__OUT__/gcd1.tsv" "GCD1")
  (princ "\nALL DONE.\n")
  (princ)
)
(c:EXTRACTALL)
"""


def build_layer_counts_json(raw_tsv: Path, out_json: Path):
    layers = defaultdict(Counter)
    total = 0
    if raw_tsv.is_file():
        with raw_tsv.open("r", encoding="gb18030", errors="replace") as f:
            f.readline()
            for line in f:
                line = line.rstrip("\r\n")
                if not line:
                    continue
                parts = line.split("\t", 1)
                if len(parts) < 2:
                    continue
                lay, etype = parts[0], parts[1]
                layers[lay][etype] += 1
                total += 1

    summary = {
        "total_entities": total,
        "layer_count": len(layers),
        "layers": {
            lay: {"total": sum(cnt.values()), "types": dict(sorted(cnt.items()))}
            for lay, cnt in sorted(layers.items(), key=lambda kv: (-sum(kv[1].values()), kv[0]))
        },
    }

    # 同时生成按出现频次降序聚合的 layer_stats.tsv（供人工核对图层名，保留在 raw_cad 目录）
    stats_path = out_json.parent / "layer_stats.tsv"
    lines = ["layer\ttotal\ttypes"]
    for lay, info in summary["layers"].items():
        type_str = ",".join("%s=%d" % (t, c) for t, c in sorted(info["types"].items()))
        lines.append("%s\t%d\t%s" % (lay or "<空图层名>", info["total"], type_str))
    try:
        stats_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    except OSError:
        pass

    raw_tsv.unlink(missing_ok=True)
    out_json.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    return summary


def load_layers_json(path: Path) -> dict:
    if not path.is_file():
        raise FileNotFoundError("--layers-json 指定的文件不存在：%s" % path)
    raw = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(raw, dict):
        raise ValueError("--layers-json 顶层必须是 JSON 对象。")
    result = {}
    for target, aliases in LAYER_JSON_KEYS.items():
        for alias in aliases:
            if alias in raw and raw[alias]:
                result[target] = str(raw[alias])
                break
    return result


def count_lines(path: Path) -> int:
    if not path.is_file():
        return 0
    try:
        return sum(1 for ln in path.read_text(encoding="gb18030", errors="replace").splitlines() if ln.strip())
    except OSError:
        return 0


def print_high_freq_layers(layer_json: Path, top_n: int = 20):
    """打印 layer_stats.tsv / layer_counts.json 前 N 个高频图层，辅助核对图层名。"""
    print("\n[图层核对] 以下为高频图层名（前 %d 个），请核对节点/管段图层是否与默认值一致：" % top_n)
    counts_path = layer_json
    if counts_path.is_file():
        try:
            data = json.loads(counts_path.read_text(encoding="utf-8"))
            rows = sorted(data.get("layers", {}).items(), key=lambda kv: -kv[1].get("total", 0))[:top_n]
            for i, (lay, info) in enumerate(rows, 1):
                types = ", ".join("%s=%d" % (t, c) for t, c in sorted(info.get("types", {}).items()))
                print("  %2d. %-28s 共 %6d 个实体（%s）" % (i, lay or "<空图层名>", info.get("total", 0), types))
            if not rows:
                print("  （layer_counts.json 中没有任何图层统计）")
        except (json.JSONDecodeError, OSError) as exc:
            print("  （读取 layer_counts.json 失败：%s）" % exc)
    else:
        print("  （未找到 layer_counts.json，无法列出图层）")

    stats = layer_json.parent / "layer_stats.tsv"
    if stats.is_file():
        print("\n[图层核对] layer_stats.tsv 前 %d 行原始记录：" % top_n)
        try:
            lines = stats.read_text(encoding="gb18030", errors="replace").splitlines()
            for ln in lines[:top_n]:
                print("  " + ln)
        except OSError as exc:
            print("  （读取 layer_stats.tsv 失败：%s）" % exc)


def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        description="使用 AutoCAD accoreconsole.exe 以只读模式无头提取管立德 CAD 管网实体数据。"
    )
    parser.add_argument("--dwg", required=True, help="输入 DWG 图纸路径（只读打开，绝不修改原图）")
    parser.add_argument("--out", required=True, help="输出目录路径（将写入 jsonl/tsv/json 文件）")
    parser.add_argument("--acad-exe", default=None, help="accoreconsole.exe 路径（可选，默认自动探测本机 AutoCAD）")
    parser.add_argument("--locale", default="zh-CN", help="AutoCAD 区域语言参数，默认 zh-CN")
    parser.add_argument("--timeout", type=int, default=180, help="超时时间（秒），默认 180")
    parser.add_argument("--node-layer", default=None, help="节点块图层名（默认 %s）" % DEFAULT_LAYERS["node_layer"])
    parser.add_argument("--pipe-layer", default=None, help="管段多段线图层名（默认 %s）" % DEFAULT_LAYERS["pipe_layer"])
    parser.add_argument("--label-layer", default=None, help="管段线侧标注图层名（默认 %s）" % DEFAULT_LAYERS["label_layer"])
    parser.add_argument("--station-layer", default=None, help="桩号标注图层名（默认 %s）" % DEFAULT_LAYERS["station_layer"])
    parser.add_argument("--hh-layer", default=None, help="户数数字图层名（默认 %s）" % DEFAULT_LAYERS["hh_layer"])
    parser.add_argument("--gcd-layer", default=None, help="实测高程点图层名（默认 %s）" % DEFAULT_LAYERS["gcd_layer"])
    parser.add_argument("--gcd1-layer", default=None, help="背景地形高程点图层名（默认 %s）" % DEFAULT_LAYERS["gcd1_layer"])
    parser.add_argument("--layers-json", default=None,
                        help="可选：从 JSON 文件一次性传入自定义图层映射（键：node_layer/pipe_layer/label_layer/"
                             "station_layer/hh_layer/gcd_layer/gcd1_layer，兼容 node/pipe/label/hh/gcd 简写）")
    return parser.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(argv)
    dwg_path = Path(args.dwg).resolve()
    if not dwg_path.is_file():
        print("[错误] 输入 DWG 文件不存在: %s" % dwg_path, file=sys.stderr)
        return 2

    try:
        accore = find_accoreconsole(args.acad_exe)
    except FileNotFoundError as exc:
        print("[错误] %s" % exc, file=sys.stderr)
        return 2

    layers = dict(DEFAULT_LAYERS)
    if args.layers_json:
        try:
            layers.update(load_layers_json(Path(args.layers_json)))
        except (FileNotFoundError, ValueError, json.JSONDecodeError) as exc:
            print("[错误] --layers-json 解析失败：%s" % exc, file=sys.stderr)
            return 2
    for key in ("node_layer", "pipe_layer", "label_layer", "station_layer",
                "hh_layer", "gcd_layer", "gcd1_layer"):
        cli_val = getattr(args, key, None)
        if cli_val:
            layers[key] = cli_val

    out_dir = Path(args.out).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    out_posix = out_dir.as_posix()

    lsp_path = out_dir / "_extract_cad.lsp"
    scr_path = out_dir / "_extract_cad.scr"
    raw_layer_tsv = out_dir / "_layer_stats_raw.tsv"

    lsp_code = build_autolisp(
        out_posix=out_posix,
        node_layer=layers["node_layer"],
        pipe_layer=layers["pipe_layer"],
        label_layer=layers["label_layer"],
        station_layer=layers["station_layer"],
        hh_layer=layers["hh_layer"],
        gcd_layer=layers["gcd_layer"],
        gcd1_layer=layers["gcd1_layer"],
    )
    # 先做纯文本占位替换，最后再对被嵌入的图层名做 AutoLISP 字符串转义
    lsp_code = lsp_code.replace("__OUT__", out_posix)
    for key, token in (("node_layer", "__NODE_LAYER__"), ("pipe_layer", "__PIPE_LAYER__"),
                       ("label_layer", "__LABEL_LAYER__"), ("station_layer", "__STATION_LAYER__"),
                       ("hh_layer", "__HH_LAYER__"), ("gcd_layer", "__GCD_LAYER__"),
                       ("gcd1_layer", "__GCD1_LAYER__")):
        lsp_code = lsp_code.replace(token, lisp_str(layers[key]))

    scr_code = '(load "%s")\n_QUIT\n' % lsp_path.as_posix()

    lsp_path.write_text(lsp_code, encoding="gbk", errors="replace")
    scr_path.write_text(scr_code, encoding="gbk", errors="replace")

    cmd = [str(accore), "/i", str(dwg_path), "/s", str(scr_path), "/readonly", "/l", args.locale]
    print("启动无头只读提取: %s" % accore)
    print("目标图纸: %s" % dwg_path)
    print("输出目录: %s" % out_dir)
    print("图层映射: " + "；".join("%s=%s" % (k, v) for k, v in layers.items()))

    t0 = time.time()
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=args.timeout)
    except subprocess.TimeoutExpired:
        print("[错误] accoreconsole 提取超时（> %d 秒）。可增大 --timeout 后重试。" % args.timeout, file=sys.stderr)
        return 1
    except OSError as exc:
        print("[错误] 无法启动 accoreconsole：%s" % exc, file=sys.stderr)
        return 2
    dt = time.time() - t0
    print("accoreconsole 完成，耗时 %.1fs，退出码 RC=%d" % (dt, proc.returncode))

    stdout_txt = proc.stdout.decode("utf-16-le", errors="replace")
    for line in stdout_txt.splitlines():
        if any(k in line for k in ("dumped", "scanned", "ALL DONE", "错误", "Error", "error")):
            print("  CAD: " + line.strip())

    layer_summary = build_layer_counts_json(raw_layer_tsv, out_dir / "layer_counts.json")
    print("layer_counts.json: 共扫描 %d 个实体，分布在 %d 个图层"
          % (layer_summary["total_entities"], layer_summary["layer_count"]))

    expected = ["nodes.jsonl", "pipes.jsonl", "pipe_labels.jsonl", "stations.jsonl",
                "households.jsonl", "gcd.tsv", "gcd1.tsv", "layer_counts.json"]
    missing = []
    file_counts = {}
    print("\n[提取摘要]")
    for fname in expected:
        p = out_dir / fname
        if p.is_file():
            if fname.endswith(".json"):
                print("  %-20s %8d bytes" % (fname, p.stat().st_size))
                file_counts[fname] = None
            else:
                cnt = count_lines(p)
                file_counts[fname] = cnt
                print("  %-20s %8d 行 / %d bytes" % (fname, cnt, p.stat().st_size))
        else:
            missing.append(fname)
            file_counts[fname] = 0
            print("  %-20s [缺失]" % fname)

    warn_lines = []
    for key, fname in (("node_layer", "nodes.jsonl"), ("pipe_layer", "pipes.jsonl")):
        cnt = file_counts.get(fname) or 0
        if cnt <= 0:
            warn_lines.append(
                "[中文警告] %s 为 0 行！当前 --%s 指定图层=%r 未提取到任何实体。"
                "请对照下方 layer_stats.tsv 高频图层名核对实际图层，改用 "
                "`--%s <真实图层名>`（或 --layers-json）后重跑抽取。"
                % (fname, key, layers[key], key)
            )
    if warn_lines:
        print("")
        for w in warn_lines:
            print(w, file=sys.stderr)
        print_high_freq_layers(out_dir / "layer_counts.json", top_n=20)

    if proc.returncode != 0 or missing:
        print("[错误] 提取未完全成功 (RC=%d, missing=%s)" % (proc.returncode, missing), file=sys.stderr)
        return 1
    if warn_lines:
        print("[错误] 核心实体抽取为 0 行，无法进入建模步骤，请按上述提示核对图层名后重跑。", file=sys.stderr)
        return 3
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
