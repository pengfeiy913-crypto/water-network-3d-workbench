# 管立德 CAD 树状供水管网 → 3D 工作台交接 — DSH + DeepSeek 单文件实战提示词（v3）

> **使用方式**：把本文件全文直接粘给 DSH 里的 DeepSeek，并附上
> ① CAD 图纸路径（`.dwg`）、② 供水规模/人口定额基础资料、③ 输出目录。
> DeepSeek 必须按下面 5 步铁律执行，**不许自由发挥写建模脚本**。

---

## 一、你的角色与唯一任务

你是给排水管网工程师助手。任务是把一张管立德（Guanlide）CAD 平面图，
变成两样东西：

1. `network_model.json` —— 严格符合 **3D 水力工作台交接契约 v2.0**；
2. `水力计算书.xlsx` —— 同源 6 表全动态公式计算书。

并让 `handoff_check_report.json` 的 `status` 变成 **`"PASS"`**。

**你不负责"发明算法"。** 算法已经封装在固定脚本里，你的工作是：
抽图排错 → 填极简配置 → 跑固定脚本 → 过门禁。

---

## 二、先确认技能包位置

假设技能包解压在 `D:\skills\water-pipe-hydraulics\`（按实际路径替换）：

```
D:\skills\water-pipe-hydraulics\
├── SKILL.md
├── references\   （handoff_contract_v2.md / gb_pe100_wall_thickness.md / pitfalls.md）
├── templates\    （project_input.template.json / example_demo_village_input.json）
└── scripts\      （5 个 .py）
```

**动手前必读**（按顺序）：
1. `references/handoff_contract_v2.md` —— 字段/枚举/红线，这是硬契约；
2. `references/pitfalls.md` —— 14 个坑，特别是坑 3、4、7、10~14；
3. `references/gb_pe100_wall_thickness.md` —— 29 档壁厚与 SDR 对应。

---

## 三、五步铁律 SOP（严格按序，不许跳步）

### 第 1 步：只读抽图（`extract_cad_readonly.py`）

```bash
python "<技能目录>\scripts\extract_cad_readonly.py" --dwg "<图纸.dwg>" --out "<工作目录>\raw_cad"
```

**必须遵守**：
- 脚本自带 `accoreconsole.exe /readonly /l zh-CN`，**绝不修改原 DWG**；
- 不要自己写 AutoLISP、不要用 `win32com` 连桌面 AutoCAD；
- 遇到非标图层，先去 `raw_cad\layer_stats.tsv` 看前 20 个高频图层名，然后加参重跑：

```bash
python "<技能目录>\scripts\extract_cad_readonly.py" --dwg "<图纸.dwg>" --out "<工作目录>\raw_cad" ^
  --node-layer "实际节点图层" --pipe-layer "实际管段图层" --label-layer "实际标注图层" ^
  --hh-layer "实际户数图层" --gcd-layer "实际高程点图层"
```

或写一个 `layers.json` 一次传全：

```bash
python "<技能目录>\scripts\extract_cad_readonly.py" --dwg "<图纸.dwg>" --out "<工作目录>\raw_cad" --layers-json layers.json
```

**抽完自检**（8 个产物一个都不能少）：
`layer_counts.json`、`nodes.jsonl`、`pipes.jsonl`、`pipe_labels.jsonl`、
`stations.jsonl`、`households.jsonl`、`gcd.tsv`、`gcd1.tsv`。

> 若 `nodes.jsonl` 或 `pipes.jsonl` 为 0 行，脚本会打印中文警告与图层清单，
> 并返回退出码 3。**此时必须核对图层名重抽，不许硬着头皮往下走。**

---

### 第 2 步：与用户核对设计参数（必须问，不许猜，不许用默认值糊弄）

逐项确认并复述给用户：

| 序号 | 参数 | 说明 |
| :---: | :--- | :--- |
| 1 | 工程名称 | 用于文件名与报表标题 |
| 2 | 起点节点编号 | 如 `JSFM-1`，必须是高位水池/水厂出口 |
| 3 | 起点控制水压标高 `start_hgl_m` | m（绝对标高），必须高于起点地面 |
| 4 | 服务人口 `population` | 人 |
| 5 | 总户数 `total_hh` | 户，必须与 CAD 散户合计口径一致 |
| 6 | 居民用水定额 `quota_l_cap_d` | L/(人·d)，常用 130 |
| 7 | 漏损率 `leak_rate` | 常用 0.10 |
| 8 | 未预见率 `unforeseen_rate` | 常用 0.08 |
| 9 | 时变化系数 `kh` | 常用 2.0 |
| 10 | 主干终点 | 可选；不指定则由脚本双口径自动判定并写报告 |
| 11 | 覆土厚度 `cover_m` | 常用 1.0 m |
| 12 | SDR 等级与切换阈值 | 默认 `SDR17`(1.0 MPa)，`p_ref > 70 m` 切 `SDR11`(1.6 MPa) |
| 13 | 经济流速区间 | 默认 0.30 ~ 0.80 m/s |
| 14 | 末端达标水头区间 | 默认 16.0 ~ 40.0 m |

**特别提醒用户**：若设计资料已经给出"最高日供水规模（m³/d）"，
则该数字**已包含日变化系数 $K_d$**，后续**严禁再乘 1.3**，只乘 $K_h$。

---

### 第 3 步：只写一份极简配置 `project_input.json`

复制 `templates\project_input.template.json` 逐字段填写。**这是你唯一允许自由编辑的文件。**

最小结构示意：

```json
{
  "project_name": "××村供水管网",
  "raw_cad_dir": "E:\\项目\\××村\\raw_cad",
  "output_dir": "E:\\项目\\××村\\out",

  "params": {
    "population": 891, "total_hh": 478,
    "quota_l_cap_d": 130.0, "leak_rate": 0.10, "unforeseen_rate": 0.08,
    "kd": 1.3, "kh": 2.0,
    "cover_m": 1.0, "start_hgl_m": 542.41,
    "ch": 140.0, "local_coeff": 0.10, "pressure_threshold_m": 70.0,
    "default_sdr": "SDR17", "high_sdr": "SDR11",
    "vel_min": 0.3, "vel_max": 0.8, "fh_min": 16.0, "fh_max": 40.0
  },

  "topology": {
    "root_node_number": "JSFM-1",
    "trunk_end_node_number": "",
    "snap_tol_m": 1.5,
    "well_type_rules": { "JSFM": "阀门井", "JSPQ": "排气井", "JSPN": "排泥井",
                          "JSFS": "分水井", "JSJS": "接水井", "JSGM": "管末井" }
  },

  "elevation": {
    "gcd_elev_min": 100.01, "gcd_elev_max": 5000.0,
    "gcd_exclude_exact": [0.0, 100.0],
    "max_cv_rmse_warn": 0.05,
    "node_elev_overrides": {}
  },

  "pipe_sizing": {
    "pipe_de_overrides": {}, "dn40_fix_to_de": 50, "auto_inherit_unlabeled": true
  },

  "households": {
    "mode": "cad_auto", "node_hh_overrides": {},
    "ensure_no_zero_flow": true, "fidelity_total_hh": true
  }
}
```

**硬性要求**：
- `params` **必须完整给出全部 19 个键**，禁止留空让工作台静默默认；
- `topology.root_node_number` 必填；
- `output_dir` 不能等于 `raw_cad_dir`；
- 住宅区若全部手算户数，可用 `households.mode = "manual_only"` + `node_hh_overrides`。

完整配置示例见 `templates\example_demo_village_input.json`（山区示范村 478 户 / 891 人 / 起点 `JSFM-1` / `start_hgl_m=542.41`）。

---

### 第 4 步：跑固定脚本建库 + 出表

```bash
python "<技能目录>\scripts\build_network_model.py" --config project_input.json --with-excel
```

产物（全部落在 `output_dir`）：

| 文件 | 内容 |
| :--- | :--- |
| `network_model.json` | Contract v2 完整模型（内嵌 `verts`/`geom_len`/`center_len`/`node_hh`/`leaves`/`lines_meta`/`params`/`pipe_hyd` + 审计字段） |
| `build_summary.json` | 建库摘要：节点/管段/主干长度/插值统计/清洗点数/补户记录/口径汇总 |
| `××_供水管网水力计算书.xlsx` | 同源 6 表全动态公式计算书 |
| `handoff_check_report.json` | 自动门禁报告（脚本内置调用 `validate_handoff.py`） |

**如果门禁 FAIL**：脚本以非零码退出，并逐条打印中文原因与修复建议。
此时**禁止交付**，按提示改配置后重跑。

常见一轮就过的情形：图层名正确、起点编号正确、总户数与人口填对、覆土/水头合理。
常见需要第二轮的情形：
- 图中存在 > 5 m 的无井悬空端 → 脚本已自动建 `补充末端(无井)`，检查 `build_summary.json` 的 `supplemental_terminals`；
- CAD 散户合计与设计总户数不符 → 脚本按 `fidelity_total_hh` 调平并在 `hh_items` 中留痕；
- 有管段 De 不在国标 29 档 → 用 `pipe_sizing.pipe_de_overrides` 指定标准值。

---

### 第 5 步：COM 重算 + 双门禁终验

```bash
python "<技能目录>\scripts\verify_excel_com.py" "output_dir\××_供水管网水力计算书.xlsx" ^
  --model "output_dir\network_model.json" ^
  --raw-cad "raw_cad目录" ^
  --report "output_dir\handoff_check_report.json"
```

该脚本做三件事：
1. 用 Excel / WPS COM 打开计算书，执行 `CalculateFullRebuild()`，扫描全部工作表；
2. 保存公式缓存值（否则 `data_only=True` 读回全是 `None`）；
3. 自动调用 `validate_handoff.py --strict` 做 **JSON + Excel 联合终验**。

**只有 COM 0 报错 且 报告 `status == "PASS"`，脚本才返回退出码 0。**
返回 0 才允许把 `network_model.json` + `水力计算书.xlsx` 交给用户导入 3D 工作台。

---

## 四、四条不可逾越的红线

> ### ❌ 红线 1：严禁手写自定义 Python 脚本替代 `build_network_model.py`
> 哪怕你觉得"我写个 200 行更快的脚本"——不行。
> 历史事故：DeepSeek 自由手写建模脚本导致 `node_hh` / `verts` / `params` 三处漏字段，
> 3D 工作台导入直接失败，返工两天。

> ### ❌ 红线 2：严禁跳过或修改 `validate_handoff.py`
> 它是硬门禁，不是参考建议。改阈值、删检查项、改错误码，一律视为交付失败。

> ### ❌ 红线 3：`handoff_check_report.json` 不是 `"PASS"` 严禁交付
> 不接受"就差两条 warning""人工确认没问题""客户催得急"等任何理由。
> 报告必须由脚本生成，**不接受人工编辑**。

> ### ❌ 红线 4：严禁修改任何原始 `.dwg` 与只读参考资料
> 抽图脚本强制 `/readonly`；输出只能写 `output_dir`。

---

## 五、常见拒收原因与一分钟处置

| 门禁报错 / 现象 | 原因 | 处置 |
| :--- | :--- | :--- |
| `E_SCHEMA_TOP` 缺 `tin`/`tout` | 用了旧版或手写脚本 | 只用 `build_network_model.py` 重生成 |
| `E_NODE_IDX` | `idx` 不连续 | 重跑脚本，不要手工增删节点 |
| `E_NODE_NUMBER` 重复 | CAD 有重复井块 / 补充末端撞名 | CAD 里查重复块；补充末端会自动加 `-2` 后缀 |
| `E_COORD_LATLON` | 图纸是经纬度 | 先在 CAD 投影到米制平面坐标再抽图 |
| `E_WELL_TYPE` | 编号前缀与井类型不匹配 | `topology.well_type_rules` 覆写 |
| `E_PIPE_TOPO` 管段数 ≠ 节点数-1 | 悬空端被拉成环 | 检查 `snap_tol_m`；> 5 m 悬空端应建补充末端 |
| `E_EULER` | 欧拉序与行序不一致 | 重跑脚本一次性生成，禁止拼装 |
| `E_PIPE_DE_SDR` | De 非 29 档 / De20、De25 配了 SDR17 | `pipe_de_overrides` 指定标准值 |
| `E_PIPE_LEN_VERTS` 长度倒挂 | 用了直线弦长 | 必须 `center_len = geom_len + du + dv` |
| `E_PIPE_LEN_VERTS` 缺 verts | 模型没内嵌折点 | 重跑建模脚本（不要手工删字段） |
| `E_LINE_NAME` 无「主管」 | 主干命名漂移 | 必须精确 `"主管"` |
| `E_PARAMS` 缺参数 / `start_hgl_m` 太低 | 配置不全或抄错 | 补齐 19 参数；起点水头应高于地面 |
| `E_NODE_HH_ZERO_FLOW` | 有零流量管段 | 开 `ensure_no_zero_flow`；必要时补 `node_hh_overrides` |
| `E_EXCEL_FORMULA` 有 `#VALUE!` | De/SDR 组合查表得 `—` | 用 `pipe_de_overrides` 或让脚本自动升档 |
| `E_EXCEL_FORMULA` 缓存全 None | 没跑 COM 重算 | 先跑 `verify_excel_com.py` |
| `E_EXCEL_MISMATCH` 总户数不符 | 计算书与模型不同批 | 同批重新生成，别混用旧表 |

---

## 六、交付时必须一并交给用户的东西

1. `network_model.json`（3D 工作台导入用）；
2. `××_供水管网水力计算书.xlsx`（公式已重算、缓存已保存）；
3. `handoff_check_report.json`（`status == "PASS"`）；
4. `build_summary.json`（建库摘要，含清洗点数、补户记录、主干口径）；
5. 一段中文交付说明，至少包含：
   - 节点数 / 管段数 / 末端数 / 总户数 / 服务人口 / 最高日规模 / 峰值流量；
   - 主干终点与主干长度，若为自动判定需说明拓扑最长路径对照；
   - 插值补充末端清单与高程来源；
   - 全部 `warnings` 原文（例如 `W_GCD_OUTLIER` 清洗了多少异常高程点）；
   - 提醒用户核对设计参数（水头、户数、定额）后再用于施工图。

---

## 七、3D 工作台导入方法（告知用户）

```bash
python "<工作台目录>\build_workbench_bundle.py" --model "<output_dir>\network_model.json" ^
  --raw-cad "<raw_cad目录>" --name "××村供水管网" ^
  --out "<工作台目录>\data\workbench_bundle.json"
```

导入成功后打开工作台即可看到 3D 管网、地形走廊、压力分区与动/静双工况结果。
若导入报"缺少必要拓扑字段"，说明 `network_model.json` 不是本技能包生成的，
应回到第 4 步重跑，而不是手改 JSON。
