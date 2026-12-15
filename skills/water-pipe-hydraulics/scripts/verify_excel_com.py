#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Excel / WPS ET COM 全表强制重算 + 零公式错误扫描 + 交接门禁联动终验。

基础能力（完整继承 v2）：
1. 自动按顺序尝试连接 `Excel.Application`、`Ket.Application`、`ET.Application`。
2. 打开指定 `.xlsx`，执行 `CalculateFullRebuild()`（不可用时退回 `CalculateFull()`）。
3. 扫描全部工作表 `UsedRange`，精确捕获 COM 错误整数码与错误文本
   （#REF! / #NAME? / #VALUE! / #DIV/0! / #N/A / #NUM! / #NULL!）。
4. 默认保存重算后的公式缓存值（`--no-save` 可关闭）；发现任何错误返回 1。

v3 增强：
5. 新增可选 `--model <network_model.json> --raw-cad <raw_cad_dir> --report <handoff_check_report.json>`。
   COM 保存公式缓存后，自动调用 `validate_handoff.py --strict` 完成 JSON + Excel 联合终验，
   只有双双通过才返回退出码 0。

用法::

    python verify_excel_com.py --xlsx 计算书.xlsx
    python verify_excel_com.py --xlsx 计算书.xlsx --model network_model.json \\
        --raw-cad raw_cad --report handoff_check_report.json
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

EXCEL_ERR_CODES = {
    -2146826281: "#DIV/0!",
    -2146826246: "#N/A",
    -2146826259: "#NAME?",
    -2146826288: "#NULL!",
    -2146826252: "#NUM!",
    -2146826265: "#REF!",
    -2146826273: "#VALUE!",
}
ERR_STRS = ("#REF!", "#NAME?", "#VALUE!", "#DIV/0!", "#N/A", "#NUM!", "#NULL!", "#SPILL!", "#CALC!")


def open_com_app(visible: bool = False):
    try:
        import win32com.client  # type: ignore
    except ImportError as exc:  # pragma: no cover - 依赖缺失路径
        raise RuntimeError("缺少 pywin32 依赖，请先安装: pip install pywin32") from exc

    errors = []
    for prog_id in ("Excel.Application", "Ket.Application", "ET.Application"):
        try:
            app = win32com.client.DispatchEx(prog_id)
            app.Visible = visible
            app.DisplayAlerts = False
            print("已连接 COM 服务: %s" % prog_id)
            return app, prog_id
        except Exception as exc:  # noqa: BLE001 - COM 异常类型多样
            errors.append("%s: %s" % (prog_id, exc))
    raise RuntimeError("无法启动任何 Excel / WPS 表格 COM 服务:\n  " + "\n  ".join(errors))


def scan_sheet_errors(ws):
    used = ws.UsedRange
    vals = used.Value
    if vals is None:
        return []
    if not isinstance(vals, tuple):
        vals = ((vals,),)
    elif vals and not isinstance(vals[0], tuple):
        vals = (vals,)

    row_start = int(used.Row)
    col_start = int(used.Column)
    found = []
    for r_off, row in enumerate(vals):
        for c_off, cell in enumerate(row):
            r_abs = row_start + r_off
            c_abs = col_start + c_off
            if isinstance(cell, int) and not isinstance(cell, bool) and cell in EXCEL_ERR_CODES:
                found.append((ws.Name, r_abs, c_abs, EXCEL_ERR_CODES[cell]))
            elif isinstance(cell, str) and any(es in cell for es in ERR_STRS):
                found.append((ws.Name, r_abs, c_abs, cell))
    return found


def col_to_letter(col_idx: int) -> str:
    letters = []
    n = col_idx
    while n > 0:
        n, rem = divmod(n - 1, 26)
        letters.append(chr(65 + rem))
    return "".join(reversed(letters))


def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        description="调用 Excel/WPS COM 强制全表重算、扫描公式错误，并可联动交接门禁终验。"
    )
    parser.add_argument("--xlsx", required=True, help="待校验的 .xlsx 文件路径")
    parser.add_argument("--no-save", action="store_true",
                        help="重算后不保存缓存值回原文件（默认会保存重算后的公式结果）")
    parser.add_argument("--visible", action="store_true", help="显示 Excel/WPS 窗口用于人工排错")
    parser.add_argument("--max-errors-print", type=int, default=30, help="最多打印的错误单元格条数，默认 30")
    parser.add_argument("--model", default=None, help="可选：network_model.json 路径，用于联合门禁终验")
    parser.add_argument("--raw-cad", default=None, help="可选：raw_cad 目录，用于联合门禁终验")
    parser.add_argument("--report", default=None, help="可选：handoff_check_report.json 输出路径")
    return parser.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(argv)
    xlsx_path = Path(args.xlsx).resolve()
    if not xlsx_path.is_file():
        print("[错误] 文件不存在: %s" % xlsx_path, file=sys.stderr)
        return 2

    if args.model and not args.report:
        args.report = str(xlsx_path.parent / "handoff_check_report.json")

    app = None
    wb = None
    com_ok = False
    try:
        app, _prog = open_com_app(visible=args.visible)
        wb = app.Workbooks.Open(str(xlsx_path))
        if hasattr(app, "CalculateFullRebuild"):
            app.CalculateFullRebuild()
        else:
            app.CalculateFull()
        time.sleep(0.5)

        if not args.no_save:
            wb.Save()

        all_errors = []
        sheet_count = int(wb.Worksheets.Count)
        print("工作簿共有 %d 个工作表:" % sheet_count)
        for si in range(1, sheet_count + 1):
            ws = wb.Worksheets(si)
            sheet_errs = scan_sheet_errors(ws)
            rows_cnt = int(ws.UsedRange.Rows.Count)
            cols_cnt = int(ws.UsedRange.Columns.Count)
            print("  - [%d] %s (UsedRange: %dx%d) -> 错误数: %d"
                  % (si, ws.Name, rows_cnt, cols_cnt, len(sheet_errs)))
            all_errors.extend(sheet_errs)

        print("全表公式错误总数: %d" % len(all_errors))
        if all_errors:
            print("发现公式错误明细：", file=sys.stderr)
            for sname, r, c, err in all_errors[: args.max_errors_print]:
                print("  [%s] %s%d -> %s" % (sname, col_to_letter(c), r, err), file=sys.stderr)
            if len(all_errors) > args.max_errors_print:
                print("  ... 其余 %d 条已省略" % (len(all_errors) - args.max_errors_print), file=sys.stderr)
            com_ok = False
        else:
            print("COM 重算校验通过：所有工作表均无任何公式错误，公式缓存已保存。")
            com_ok = True
    except Exception as exc:  # noqa: BLE001 - COM 异常类型多样
        print("[错误] COM 重算校验失败: %s" % exc, file=sys.stderr)
        com_ok = False
    finally:
        if wb is not None:
            try:
                wb.Close(SaveChanges=False)
            except Exception:  # noqa: BLE001
                pass
        if app is not None:
            try:
                app.Quit()
            except Exception:  # noqa: BLE001
                pass

    if not com_ok:
        print("[阻断] COM 重算未通过（存在公式错误或 COM 异常），不予交付。", file=sys.stderr)
        return 1

    # 未提供 --model 时，仅完成 COM 校验即返回 0
    if not args.model:
        return 0

    # 联合门禁终验：COM 已保存缓存，此处必须同时带上 excel_path 做完整校验
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    try:
        from validate_handoff import validate_handoff_model, print_report
    except ImportError as exc:
        print("[错误] 无法导入 validate_handoff.py：%s" % exc, file=sys.stderr)
        return 1

    model_file = Path(args.model)
    if not model_file.is_file():
        print("[错误] 模型文件不存在：%s" % model_file, file=sys.stderr)
        return 1
    try:
        model = json.loads(model_file.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        print("[错误] 模型文件不是合法 UTF-8 JSON：%s" % exc, file=sys.stderr)
        return 1

    print("\n========== 交接契约 v2.0 联合终验（strict，含 Excel 缓存值复核） ==========")
    report = validate_handoff_model(
        model,
        raw_cad_dir=args.raw_cad,
        excel_path=str(xlsx_path),
        strict=True,
    )
    print_report(report)
    if args.report:
        rp = Path(args.report)
        rp.parent.mkdir(parents=True, exist_ok=True)
        rp.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print("校验报告已写入：%s" % rp)

    if report["status"] != "PASS":
        print("[阻断] JSON + Excel 联合终验未通过（报告状态 %s），不予交付。" % report["status"], file=sys.stderr)
        return 1

    print("[放行] COM 重算 0 报错 + 交接契约 v2.0 联合终验 PASS，准予交付。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
