---
name: water-pipe-hydraulics
description: 从管立德（Guanlide）CAD 供水管网 DWG 只读抽取节点/管段/高程/户数，按 3D 水力工作台交接契约 v2.0 生成 network_model.json 与全动态 6 表水力计算书，并以 validate_handoff.py 硬门禁（不 PASS 不许交付）放行。适用于农村供水管网水力计算、树状管网建模、Excel 计算书出具与 3D 工作台导入。
---

# 管立德 CAD 树状供水管网 → 3D 工作台交接（DSH + DeepSeek 硬约束版 v3）

> **本技能的使用者（DeepSeek）只做三件事**：抽图排错 → 填 `project_input.json` → 跑固定脚本过门禁。
> **严禁手写自定义 Python 建模脚本**，严禁修改 `validate_handoff.py`，严禁未 PASS 就交付。

---

## 0. 30 秒判断该不该用本技能

适用：有管立德出图的 `.dwg` 供水管网平面图（含 `给水节点`、`给水主管`、`给水管道线侧标注`、`户数数字`、`GCD` 等图层），需要出**树状管网水力计算书**并导入 **3D 水力工作台**。

不适用：环状管网、雨污水管网、需要 EPANET 稳态/延时模拟的场景。

---

## 1. 五步铁律 SOP（照做，不要自由发挥）

### 第 1 步：只读抽图

```bash
python scripts/extract_cad_readonly.py --dwg "<图纸.dwg>" --out "<工作目录>/raw_cad"
```

- 脚本强制 `accoreconsole.exe /readonly /l zh-CN`，**绝不修改原 DWG**。
- 若 `nodes.jsonl` 或 `pipes.jsonl` 为 0 行：脚本会打印中文警告并列出 `layer_stats.tsv` 前 20 个高频图层名。
  此时**必须**用自定义图层名重跑：

```bash
python scripts/extract_cad_readonly.py --dwg "<图纸.dwg>" --out "<工作目录>/raw_cad" \
  --node-layer "实际节点图层名" --pipe-layer "实际管段图层名"
# 或用 --layers-json layers.json 一次性传全部映射
```

- 抽完核对 8 个产物：`layer_counts.json`、`nodes.jsonl`、`pipes.jsonl`、`pipe_labels.jsonl`、
  `stations.jsonl`、`households.jsonl`、`gcd.tsv`、`gcd1.tsv`。

### 第 2 步：与用户核对设计参数（必须问，不许猜）

逐项确认并记录：

1. 工程名称 `project_name`；
2. 起点节点编号 `root_node_number`（如 `JSFM-1`）与起点控制水压标高 `start_hgl_m`（m）；
3. 服务人口 `population` 与总户数 `total_hh`；
4. 居民用水定额 `quota_l_cap_d`（L/(人·d)）、漏损率 `leak_rate`、未预见率 `unforeseen_rate`；
5. 时变化系数 `kh`；**若设计资料已给“最高日供水规模”，严禁再乘 `kd=1.3`**；
6. 主干终点 `trunk_end_node_number`（可选；不指定则由脚本按双口径最长路径自动判定并写报告）；
7. 覆土厚度 `cover_m`、SDR 默认/高压等级与切换阈值 `pressure_threshold_m`。

### 第 3 步：只写极简配置 `project_input.json`

复制 `templates/project_input.template.json` 逐字段填写。**这一步是唯一允许你自由编辑的文件。**

强制要求：
- `params` 段必须完整给出模板中列出的全部键（`cover_m, ch, local_coeff, pressure_threshold_m, default_sdr, high_sdr, vel_min, vel_max, fh_min, fh_max, kd, kh, quota_l_cap_d, leak_rate, unforeseen_rate, total_hh, population, start_hgl_m`），**禁止留空让工作台静默默认**；
- `topology.root_node_number` 必填；
- `households.mode` 取 `"cad_auto"`（自动归属+零流量消除）或 `"manual_only"`（完全按 `node_hh_overrides`）；
- `output_dir` 不得与 `raw_cad_dir` 相同。

### 第 4 步：跑固定脚本建库 + 出表

```bash
python scripts/build_network_model.py --config project_input.json --with-excel
```

产物（全部写入 `output_dir`）：
- `network_model.json` —— 严格符合 Contract v2，内嵌 `verts` / `geom_len` / `center_len` / `node_hh` / `leaves` / `lines_meta` / `params` / `pipe_hyd`，以及审计字段 `hh_items` / `hh_cum_items` / `inherit_notes` / `dn40_notes` / `interp_info`；
- `build_summary.json` —— 建库摘要；
- `水力计算书.xlsx` —— 同源 6 表全动态公式；
- `handoff_check_report.json` —— 自动门禁报告（脚本内置调用 `validate_handoff.py`）。

**若门禁 FAIL，脚本以非零码退出并逐条打印中文原因与修复建议——此时禁止交付，改配置后重跑。**

### 第 5 步：COM 重算 + 双门禁终验

```bash
python scripts/verify_excel_com.py "output_dir/水力计算书.xlsx" \
  --model "output_dir/network_model.json" \
  --raw-cad "raw_cad目录" \
  --report "output_dir/handoff_check_report.json"
```

- 该脚本先用 Excel/WPS COM 执行 `CalculateFullRebuild()` 并保存公式缓存，扫描全表公式错误；
- 再自动调用 `validate_handoff.py --strict` 做 **JSON + Excel 联合终验**；
- **只有 COM 0 报错 且 报告 status == "PASS" 才返回退出码 0**。

---

## 2. 醒目红线禁令（违反任一条即视为交付失败）

1. ❌ **严禁手写自定义 Python 脚本替代 `build_network_model.py`**。任何“我写个脚本算一下”的行为都算违规。
2. ❌ **严禁跳过或修改 `validate_handoff.py`**。它是硬门禁，不是参考建议。
3. ❌ **`handoff_check_report.json` 不是 `"PASS"` 严禁交付**，不得以“就差一点点”“人工确认没问题”放行。
4. ❌ 严禁修改、覆盖、重命名任何原始 `.dwg` 与只读参考目录中的文件。
5. ❌ 严禁把 `network_model` 的契约字段改写成别的名字（如 `nodeList`、`edges`、`mainPipe`）。
6. ❌ 严禁把主干 `line_name` 写成 `"主干管"`/`"干管"`/`"Main"`——必须精确为 `"主管"`。
7. ❌ 严禁用直线弦长 `hypot(dx, dy)` 代替 `center_len = geom_len + du + dv`。
8. ❌ 严禁为了“凑连通”把端点吸附容差放大到 5.0 m 以上制造假环。

---

## 3. Contract v2.0 必填字段一页速查

顶层必填（缺一即 `E_SCHEMA_TOP`）：

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `nodes` | list | 非空；`idx` 严格 0..N-1 |
| `pipes` | list | 长度必须 N-1 |
| `ordered_pipe_rows` | list[int] | 覆盖全部 `pi`，严格父边先于子边 |
| `tin` / `tout` | dict | key 为 `str(idx)`，值为整数欧拉序 |
| `root_idx` | int | 起点节点索引，必须在 `[0, N-1]` |
| `params` | dict | 19 个核心参数必须齐全且为合法数值 |
| `node_hh` | dict | `str(idx) → 非负整数`，合计必须 == `params.total_hh` |

节点字段：`idx`, `node_number`（全局唯一非空字符串）, `x`, `y`, `final_elev`（米制平面直角坐标 + 有限高程）, `well_type`。

管段字段：`pi`, `handle`, `u_dir`, `v_dir`, `de`（国标 29 档）, `geom_len`, `center_len`, `verts`（≥2 个 `[x, y, bulge]`）, `line_name`, `parent_line`, `start_sta_str`, `end_sta_str`。

详细字段表、枚举值、红线与修复对照见 [handoff_contract_v2.md](./references/handoff_contract_v2.md)。

---

## 4. 高频排错速查

| 现象 | 门禁错误码 | 一分钟处置 |
| :--- | :--- | :--- |
| 节点/管段 0 行 | —（抽图阶段） | 看 `layer_stats.tsv` 前 20 行，用 `--node-layer/--pipe-layer` 重抽 |
| `idx` 不连续 | `E_NODE_IDX` | 重跑建模脚本，不要手工增删节点 |
| 节点编号重复 | `E_NODE_NUMBER` | CAD 里查重复井块 / 补充末端命名冲突 |
| 坐标像经纬度 | `E_COORD_LATLON` | 图纸未投影，先在 CAD 中做投影变换再抽图 |
| 井类型命名漂移 | `E_WELL_TYPE` | 用 `topology.well_type_rules` 覆写映射 |
| 管段数 ≠ 节点数-1 | `E_PIPE_TOPO` | 端点被拉成环，检查 `snap_tol_m` 与悬空末端 |
| 欧拉序不嵌套 | `E_EULER` | 重新一次性生成，禁止拼装 `tin/tout` |
| De 非标准档 | `E_PIPE_DE_SDR` | `DN40` 笔误按 `De40`/`De50` 配置；非标值用 `pipe_de_overrides` |
| 长度倒挂 | `E_PIPE_LEN_VERTS` | 严禁直线弦长替代 `geom_len + du + dv` |
| 主干名字不对 | `E_LINE_NAME` | 必须精确 `"主管"` |
| 参数缺失/越界 | `E_PARAMS` | 补齐 19 个参数；`start_hgl_m` 必须高于起点地面 |
| 零流量管段 | `E_NODE_HH_ZERO_FLOW` | 开 `ensure_no_zero_flow`，或补 `node_hh_overrides` |
| Excel 有 `#REF!` | `E_EXCEL_FORMULA` | 跑 `verify_excel_com.py` 定位具体单元格 |
| Excel 缓存全 None | `E_EXCEL_FORMULA` | 先跑 `verify_excel_com.py` 保存公式缓存再校验 |
| Excel 总户数/总管长不符 | `E_EXCEL_MISMATCH` | 计算书与模型必须同批生成，不要混用旧表 |

完整 9 大坑位与 3D 交接新坑见 [pitfalls.md](./references/pitfalls.md)。

---

## 5. 本技能目录结构

```
water-pipe-hydraulics/
├── SKILL.md                              # 本文件：5 步 SOP + 红线
├── references/
│   ├── handoff_contract_v2.md            # Contract v2.0 字段/类型/枚举/红线
│   ├── gb_pe100_wall_thickness.md        # GB/T 13663.2-2018 PE100 壁厚表
│   └── pitfalls.md                       # 9 大坑 + 3D 交接防坑
├── templates/
│   ├── project_input.template.json       # 极简配置模板
│   └── example_demo_village_input.json   # 山区示范村完整配置示例
├── docs/
│   ├── DSH_DeepSeek提示词_单文件版_v3.md  # 单文件实战提示词
│   └── 使用说明_DSH版.md                  # 上手指南与常见问题
└── scripts/
    ├── extract_cad_readonly.py           # 只读抽图（支持自定义图层映射 + 空抽预警）
    ├── build_network_model.py            # 配置驱动建库（核心）
    ├── export_excel_book.py              # 同源 6 表全动态 Excel（内置独立求解器）
    ├── validate_handoff.py               # 硬门禁（核心）
    └── verify_excel_com.py               # COM 重算 + 联合门禁
```

依赖：`numpy`、`matplotlib`（TIN 插值）、`xlsxwriter`（出表）、`openpyxl`（Excel 校验）、
`pywin32`（COM 重算）。缺哪个脚本会给出中文安装提示。
