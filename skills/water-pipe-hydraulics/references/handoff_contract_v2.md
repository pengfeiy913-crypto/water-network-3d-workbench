# 3D 水力工作台交接契约 v2.0（`network_model.json` 标准）

> 本文件是 `water-pipe-hydraulics` 技能包与 **供水管网 3D 水力工作台 v1.2** 之间的唯一数据契约。
> 契约由 `scripts/validate_handoff.py` 机械执行；**报告 `status` 不为 `"PASS"` 一律禁止交付**。
>
> 权威消费方：`build_workbench_bundle.py`（`validate_and_normalize_model` / `build_project_bundle`）、
> `engine/hydraulics.py`（`GB_WALL_THICKNESS` / `solve_hydraulics`）、`exporters/excel_rebuilder.py`。

- 契约版本：`2.0`
- 顶层必须是 JSON **对象**（dict），编码 **UTF-8 无 BOM**
- 坐标必须为 **米制平面直角坐标**（如 CGCS2000 3 度带，x≈49 万、y≈341 万），**不是经纬度**

---

## 1. 顶层字段（缺一即 `E_SCHEMA_TOP`）

| 字段 | 类型 | 必填 | 契约要求 | 报错码 |
| :--- | :--- | :---: | :--- | :--- |
| `nodes` | `list[dict]` | ✅ | 非空；`idx` 严格为 `0..N-1` | `E_NODE_IDX` |
| `pipes` | `list[dict]` | ✅ | 长度必须 `== N - 1` | `E_PIPE_TOPO` |
| `ordered_pipe_rows` | `list[int]` | ✅ | 覆盖全部 `pi`，不重不漏，**严格父边先于子边** | `E_PIPE_TOPO` |
| `tin` | `dict[str,int]` | ✅ | key 完整覆盖 `str(0)..str(N-1)` | `E_EULER` |
| `tout` | `dict[str,int]` | ✅ | 同上，且 `tin[u] <= tout[u]` | `E_EULER` |
| `root_idx` | `int` | ✅ | 必须在 `[0, N-1]`，且入度为 0 | `E_NODE_IDX` / `E_PIPE_TOPO` |
| `params` | `dict` | ✅ | 19 个核心参数齐全且类型合法 | `E_PARAMS` |
| `node_hh` | `dict[str,int]` | ✅ | 非空；合计 **精确等于** `params.total_hh` | `E_NODE_HH_ZERO_FLOW` |

### 1.1 建议同时提供的辅助字段（工作台会消费，缺失时自动降级）

| 字段 | 说明 |
| :--- | :--- |
| `project_name` | 工程名称，导出 Excel 与 bundle 标题使用 |
| `leaves` | 叶子节点 idx 列表（缺失时工作台按出度为 0 自动推算） |
| `lines_meta` | 管线分解表：`line_name/parent_line/fork_station_m/fork_station_str/total_len_m/seg_count/start_node/end_node` |
| `pipe_hyd` | 逐管段水力结果（`q_ls/p_ref/sdr/wall/di_mm/vel/hf/hj/hw/hgl_u/fh_u/hgl_v/fh_v/gfh_v`） |
| `node_hyd` | 逐节点水力结果（`hh/sub_hh/demand_ls/q_ls/pipe_elev/hgl/fh/gfh`） |
| `hh_items` | 户数归属明细（`handle/hh_count/x/y/node_idx/node_number/dist_m/assign_mode/assign_note`） |
| `hh_cum_items` | `.00` 累计标注对账（`cum_text/cum_val/ref_node_number/tree_cum_hh/diff`） |
| `inherit_notes` | 无标注管段拓扑继承说明，key 为 `str(pi)` |
| `dn40_notes` | `DN40` 笔误对照说明，key 为 `str(pi)` |
| `interp_info` | TIN 插值统计与主干口径（`cv_median/cv_p90/cv_max/supplemental_terminals/trunk_note`） |

---

## 2. 节点对象 `nodes[i]`

| 字段 | 类型 | 必填 | 契约要求 | 报错码 |
| :--- | :--- | :---: | :--- | :--- |
| `idx` | `int` | ✅ | **严格等于数组下标** `i` | `E_NODE_IDX` |
| `handle` | `str` | 建议 | CAD 实体句柄，用于溯源 | — |
| `node_number` | `str` | ✅ | 非空、**全局唯一** | `E_NODE_NUMBER` |
| `block` | `str` | 建议 | CAD 块名 | — |
| `well_type` | `str` | ✅ | 非空，且与编号前缀规范一致 | `E_WELL_TYPE` |
| `x` | `float` | ✅ | 有限数值，米制东坐标 | `E_NODE_COORD` |
| `y` | `float` | ✅ | 有限数值，米制北坐标 | `E_NODE_COORD` |
| `final_elev` | `float` | ✅ | 有限数值，地面高程（m） | `E_NODE_COORD` |
| `orig_existing_elev` | `float \| null` | 建议 | CAD 原始高程（可能为 100.0 占位） | — |
| `is_interpolated` | `bool` | 建议 | 是否为插值/补充末端 | — |
| `elev_source` | `str` | 建议 | 高程来源说明（`CAD实测高程` / `GCD+实测节点TIN插值` / `人工覆盖` 等） | — |
| `cad_station` | `float` | 建议 | CAD `NodeStation` 桩号（m） | — |

### 2.1 井类型规范（`E_WELL_TYPE`）

编号前缀与 `well_type` 必须自洽，否则报错：

| 编号前缀 | 必须包含的关键字 |
| :--- | :--- |
| `JSFM` | `阀门` |
| `JSPQ` | `排气` |
| `JSPN` | `排泥` |
| `JSFS` | 建议 `分水` |
| `JSJS` | 建议 `接水` |
| `JSGM` | 建议 `管末` |

另外：`well_type` 含 `"闸阀"` 或 `"蝶阀"` 但不含 `"阀门"` 视为命名漂移，直接报错。
补充末端（无井悬空端）统一写 `well_type = "补充末端(无井)"`、`block = "虚拟末端"`。

可通过 `project_input.json` 的 `topology.well_type_rules` 覆写映射：

```json
"well_type_rules": { "JSFM": "阀门井", "JSPQ": "排气井", "JSPN": "排泥井",
                     "JSFS": "分水井", "JSJS": "接水井", "JSGM": "管末井" }
```

---

## 3. 管段对象 `pipes[i]`

| 字段 | 类型 | 必填 | 契约要求 | 报错码 |
| :--- | :--- | :---: | :--- | :--- |
| `pi` | `int` | ✅ | 全网唯一，与 `ordered_pipe_rows` 对应 | `E_PIPE_TOPO` |
| `handle` | `str` | 建议 | CAD 多段线句柄 | — |
| `u_dir` | `int` | ✅ | 上游节点 idx，`0..N-1` | `E_PIPE_TOPO` |
| `v_dir` | `int` | ✅ | 下游节点 idx，`0..N-1` 且 `!= u_dir` | `E_PIPE_TOPO` |
| `de` | `int` | ✅ | **必须是国标 29 档**之一（见 §6） | `E_PIPE_DE_SDR` |
| `geom_len` | `float` | ✅ | `> 0`，CAD 多段线真实几何净长（m） | `E_PIPE_LEN_VERTS` |
| `center_len` | `float` | ✅ | `> 0`，且 `>= geom_len - 0.05` | `E_PIPE_LEN_VERTS` |
| `verts` | `list[[x,y,bulge]]` | ✅ | **≥ 2 点**（strict 模式必须内嵌），首尾须贴近 u/v 节点 | `E_PIPE_LEN_VERTS` |
| `label_len` | `float \| null` | 建议 | 线侧标注 `L=` 值（m） | — |
| `line_name` | `str` | ✅ | 主干精确 `"主管"`；支管匹配 `^Z\d+(-\d+)*$` | `E_LINE_NAME` |
| `parent_line` | `str` | 建议 | 分叉所属父管线，主干为 `"-"` | — |
| `fork_station_m` / `fork_station_str` | `float` / `str` | 建议 | 分叉处父管线桩号 | — |
| `start_sta_m` / `end_sta_m` | `float` | 建议 | 本线内起终点桩号（m） | — |
| `start_sta_str` / `end_sta_str` | `str` | 建议 | 桩号字符串（如 `Z1-1-K0+123.45`） | — |
| `du` / `dv` | `float` | 建议 | 首末折点到节点圆心距离（井室打断偏移，m） | — |
| `de_source` | `str` | 建议 | `线侧实标` / `拆分实标` / `拆分实标(文字远移)` / `拓扑继承(待核)` / `XDATA管径` / `人工覆盖(pipe_de_overrides)` | — |
| `is_dn40_typo` | `bool` | 建议 | 是否为 `DN40` 笔误段 | — |
| `xdata_dn` | `int \| null` | 建议 | CAD XDATA `Pipe_DN` | — |

### 3.1 长度口径红线（`E_PIPE_LEN_VERTS`）

$$\text{center\_len} = \text{geom\_len} + d_u + d_v$$

- `geom_len`：`LWPOLYLINE` 用 `vlax-curve-getDistAtParam` 取得的**真实几何净长**；
- `d_u`、`d_v`：首/末折点到各自匹配节点圆心的欧氏距离（井室打断偏移，实测常见 1.2~3.0 m）；
- **严禁**用起终节点直线距离 `hypot(dx, dy)` 代替 —— 弯曲段会系统性偏短，示范项目 B 曾因此全网少算 199.24 m；
- 断言：`all(center_len >= geom_len - 0.05)`；
- 井室打断真实段数按 `du + dv > 0.01 m` 统计（**不得**用 `|center_len - geom_len| > 0.01` 混判弯曲段）。

### 3.2 `verts` 红线

- 至少 2 个点，每点为 `[x, y, bulge]`（bulge 为圆弧凸度，直线填 `0`）；
- `strict=True`（默认）：`verts` 必须**直接内嵌在 `network_model.json`**，防止 3D 支管退化成直线；
- `strict=False`：允许回退到 `raw_cad/pipes.jsonl` 中按 `handle` 匹配的折点；
- 首点须贴近 `u_dir` 节点、末点须贴近 `v_dir` 节点（容差 `max(5.0 m, 2% 段长)`）；
- 若 CAD 中多段线绘制方向与拓扑方向相反，脚本会**自动反转折点并翻转 bulge 符号**后写入。

---

## 4. 拓扑红线（`E_PIPE_TOPO`）

必须构成**以 `root_idx` 为根的连通有向树**：

1. `len(pipes) == N - 1`；
2. 每个非根节点**入度严格为 1**，根节点入度为 0；
3. 无孤立节点（除根外每个节点都有入流边）；
4. 从 `root_idx` 出发可达全部 N 个节点（1 个连通分量）；
5. 无环（有向 DFS 无回边）；
6. `ordered_pipe_rows` 完整覆盖全部 `pi`，且**父边先于子边**。

常见失败原因：端点吸附容差被放大到 5 m 以上，把悬空末端错误吸到邻近支管形成假环
（山区示范村 348 号管段末端距最近井 `JS-118` 达 **27.06 m**，必须建 `补充末端(无井)` 而非硬拉）。

---

## 5. 欧拉序红线（`E_EULER`）

对每条有向边 `u -> v` 必须满足：

$$\text{tin}[u] < \text{tin}[v] \le \text{tout}[v] \le \text{tout}[u]$$

- `tin` / `tout` 的 key 必须**完整覆盖** `str(0)..str(N-1)`（不得用 int key、不得缺项）；
- 值必须为**整数**；
- 叶子节点满足 `tin == tout`；
- 欧拉序的 DFS 子节点遍历顺序必须与 `ordered_pipe_rows` 的行序**完全一致**；
- 用途：Excel 主表用 `SUMIFS(q, tin>=tin_u, tin<=tout_u)` 一次算出下游累计流量，避免循环引用。

---

## 6. 管径与 SDR 红线（`E_PIPE_DE_SDR`）

`de` 必须是 GB/T 13663.2-2018 PE100 的 **29 档标准公称外径**之一：

```
20, 25, 32, 40, 50, 63, 75, 90, 110, 125, 140, 160, 180, 200, 225,
250, 280, 315, 355, 400, 450, 500, 560, 630, 710, 800, 900, 1000, 1200
```

SDR 只允许五档，且与公称压力对应关系**严禁混淆**：

| SDR | 系列 | PN (MPa) | 水头 (m) |
| :--- | :--- | :---: | :---: |
| `SDR26` | S12.5 | 0.6 | 60 |
| `SDR21` | S10 | 0.8 | 80 |
| `SDR17` | S8 | **1.0** | 100 |
| `SDR13.6` | S6.3 | 1.25 | 125 |
| `SDR11` | S5 | **1.6** | 160 |

> **`1.0 MPa = SDR17`、`1.6 MPa = SDR11`** —— 写反是最常见的事故。

**De20 / De25 严禁配 `SDR17`**（国标无此规格），必须 `SDR13.6` 或 `SDR11`。
`pipe_hyd[pi].sdr` 若存在，必须与所选 De 在国标表中有对应壁厚。

`DN40` 笔误：CAD 标注 `DN40` 而 XDATA 为 `Pipe_DN=40` 时，按 `pipe_sizing.dn40_fix_to_de`
（默认 `50`，即 `De50`）换算，并在 `dn40_notes` 与《待复核异常清单》中记录对照关系。

---

## 7. 主干/支管命名红线（`E_LINE_NAME`）

- 全网必须存在 `line_name` **精确等于 `"主管"`** 的管段；
- 严禁 `"主干管"`、`"干管"`、`"主管线"`、`"Main"`、`"main"`、`"TRUNK"` 等写法；
- 支管必须匹配正则 `^Z\d+(-\d+)*$`：`Z1`、`Z2`、`Z1-1`、`Z1-1-1`、`Z17-4` 均合法；
- 命名规则：从起点按向下最长路径延续主干；每个分叉点其余分支按分叉桩号升序编 `Z1, Z2, ...`，
  二级支管为 `Z1-1, Z1-2, ...`；
- 桩号：主干 `K0+000.00` 起算；支管在本线内从 `K0+000.00` 起算，并冠以线名（如 `Z1-K0+123.45`）。

---

## 8. 参数红线（`E_PARAMS`）

`params` 必须**完整**包含以下 19 个键，且**禁止依赖工作台静默默认值**：

| 键 | 类型 | 合理范围 / 说明 |
| :--- | :--- | :--- |
| `cover_m` | `float` | `>= 0`，管顶覆土，常用 `1.0` |
| `ch` | `float` | `> 0`，海曾-威廉系数，PE100 常用 `140` |
| `local_coeff` | `float` | `>= 0`，局部水损占沿程比例，常用 `0.10` |
| `pressure_threshold_m` | `float` | `> 0`，SDR 切换阈值，常用 `70.0` |
| `default_sdr` | `str` | 五档之一，常用 `"SDR17"`（1.0 MPa） |
| `high_sdr` | `str` | 五档之一，常用 `"SDR11"`（1.6 MPa） |
| `vel_min` | `float` | `> 0`，经济流速下限，常用 `0.30` |
| `vel_max` | `float` | `> vel_min`，经济流速上限，常用 `0.80` |
| `fh_min` | `float` | `>= 0`，末端达标水头下限，常用 `16.0` |
| `fh_max` | `float` | `> fh_min`，末端水头上限，常用 `40.0` |
| `kd` | `float` | 日变化系数，**仅作说明，已知最高日规模时严禁再乘** |
| `kh` | `float` | 时变化系数，常用 `2.0` |
| `quota_l_cap_d` | `float` | `> 0`，居民生活定额 L/(人·d)，常用 `130` |
| `leak_rate` | `float` | `0~1`，管网漏损率，常用 `0.10` |
| `unforeseen_rate` | `float` | `0~1`，未预见用水率，常用 `0.08` |
| `total_hh` | `int` | `> 0`，必须与 `sum(node_hh.values())` 精确相等 |
| `population` | `int` | `> 0`，服务人口 |
| `start_hgl_m` | `float` | `> 起点地面高程`，起点控制水压标高 |
| `root_out_de` | `int` | 29 档之一，起点唯一出流主管公称外径 |

附加约束：
- `start_hgl_m > root_elev`（否则 `E_PARAMS`）；
- 起点自由水头 `start_hgl_m - (root_elev - cover_m - root_out_de/2000) > 0`；
- 可选 `pop_per_hh`、`q_per_hh_ls`、`q_day_m3` 供工作台/Excel 对齐。

---

## 9. 户数与零流量红线（`E_NODE_HH_ZERO_FLOW`）

1. `node_hh` 必须为**非空 dict**，key 全为合法 `str(idx)`（`str(0)..str(N-1)`）；
2. value 必须为非负**整数**；
3. `sum(node_hh.values())` 必须**精确等于** `int(params.total_hh)`；
4. 计算每条管段的下游累计户数 `sub_hh[v]`，**严禁任何管段 `sub_hh[v] <= 0`**（零流量红线）；
5. 所有叶子节点必须 `hh >= 1`；
6. 起点 `node_hh` 必须为 0（户数不挂在起点）。

消除零流量的合法做法（由 `build_network_model.py` 自动执行）：

- **规则一 无分叉尾段下推**：从空户数叶子向上回溯，遇非分叉父节点且有户数则整段下推到该叶子；
- **规则二 分叉口邻近调整（保真优先）**：仅从**同分支父三通节点自身户数**调出，
  **严禁跨子树抽调**（示范项目 B 曾从 `JS-65` 跨子树调 1 户给 `JSFM-36`，导致 `JS-63` 的 `23.00` 校验变成 `22`）；
- 调户后**必须程序化重跑全部 `.00` 累计校验**并如实写入吻合率，严禁人工填写。

---

## 10. Excel 联动红线（`E_EXCEL_FORMULA` / `E_EXCEL_MISMATCH`）

传入 `--excel` 时额外校验：

1. 必须存在核心工作表：`参数设置与汇总`、`国标管径壁厚表`、`水力计算主表`、`末端水力校核表`；
2. 全部工作表不得出现 `#REF!`、`#NAME?`、`#VALUE!`、`#DIV/0!`、`#N/A`、`#NUM!`、`#NULL!`；
3. `水力计算主表` 数据行数必须等于 `len(nodes)`（首行为起点控制行，其余为 `len(pipes)` 条管段）；
4. 若缓存值**全为 None**，明确报错提示先运行 `verify_excel_com.py` 保存公式缓存；
5. 缓存值存在时，核对首页总户数与 `params.total_hh`、总管长与 `sum(center_len)`。

模板强制约定的公式形态：

| 位置 | 公式要求 |
| :--- | :--- |
| 首页「起点地面控制高程」 | `=INDEX(水力计算主表!Q5:Q...,1)`（Q 列为「终点地面高程」），**严禁硬编码** |
| 首页「最不利末端自由水头」 | `=MIN(末端水力校核表!K5:K...)`，**严禁引用 `水力计算主表`** |
| 首页汇总区全部数量/长度/高程指标 | 必须为 `=` 开头的跨表动态公式 |
| 主表 `节点户数` | `=SUMIF(户数归属明细!E:E, 本行终点编号, 户数归属明细!D:D)` |
| 主表 `管段流量 Q` | `=SUMIFS(q列, tin列, ">="&本行tin, tin列, "<="&本行tout)` |
| 主表 `参考水头 p_ref` | `=MAX(fh_u, HGL_u - 本行终点管中心高程)`（**不得用本行终点水头，防循环引用**） |
| 主表 `壁厚 e` | `=INDEX(国标管径壁厚表!$B$5:$F$33, MATCH(De,$A$5:$A$33,0), MATCH(选用SDR,$B$4:$F$4,0))` |
| 主表 `图纸hf(对照)` | 必须写动态海曾-威廉公式，禁止填死 Python 算好的常数 |
| 蓝底人工可调列（如「人工指定SDR」） | 留空或填纯文本/纯数值，**不得写 `=0` 之类的公式** |

函数白名单（兼容 Excel 2010 / WPS）：`INDEX`、`MATCH`、`SUMIF`、`SUMIFS`、`IF`、`MAX`、`MIN`、
`PI`、`COUNTA`、`COUNTIF`、`ISNUMBER`、`ABS`、`ROUND`。
**禁止** `XLOOKUP`、`FILTER`、`LET`、`LAMBDA`、`TEXTJOIN` 等高版本专属函数。

---

## 11. 校验报告结构（固定契约）

```json
{
  "contract_version": "2.0",
  "status": "PASS | FAIL",
  "strict": true,
  "summary": {
    "node_count": 350, "pipe_count": 349, "leaf_count": 46,
    "total_hh": 478, "total_len_m": 12345.678,
    "error_count": 0, "warning_count": 2
  },
  "errors":   [{ "code": "E_...", "field": "...", "message": "中文原因", "fix_hint": "中文修复指引" }],
  "warnings": [{ "code": "W_...", "field": "...", "message": "中文原因", "fix_hint": "中文建议" }]
}
```

- 任一 `errors` 存在 ⇒ `status = "FAIL"`、CLI 退出码 `1`；
- `warnings` 不影响放行，但必须阅读；
- 交付前 `handoff_check_report.json` 的 `status` 必须是 `"PASS"`。

---

## 12. 完整错误码索引

| 错误码 | 触发条件 | 典型修复 |
| :--- | :--- | :--- |
| `E_SCHEMA_TOP` | 顶层非 dict 或缺 8 个必填字段 | 用 `build_network_model.py` 重新生成 |
| `E_NODE_IDX` | `idx` 不连续 / `root_idx` 越界 | 重跑脚本，勿手工增删节点 |
| `E_NODE_NUMBER` | 编号为空或重复 | 查 CAD 重复井块 |
| `E_NODE_COORD` | 坐标/高程非有限数值 | 补插高程，勿写 None |
| `E_COORD_LATLON` | 全部节点像经纬度 | 图纸投影后再抽图 |
| `E_WELL_TYPE` | 井类型为空或命名漂移 | `well_type_rules` 覆写 |
| `E_PIPE_TOPO` | 非树 / 行序错 / 覆盖不全 | 检查吸附容差与悬空末端 |
| `E_EULER` | 欧拉序缺键、非整数、不嵌套 | 一次性重新生成 |
| `E_PIPE_DE_SDR` | De 非 29 档 / SDR 非法 / 小口径配错 | `dn40_fix_to_de`、`pipe_de_overrides` |
| `E_PIPE_LEN_VERTS` | 长度倒挂 / 缺 verts / 折点不符 | 用 `geom_len + du + dv`，内嵌 verts |
| `E_LINE_NAME` | 无「主管」/ 支管名不规范 | 精确命名 `主管`、`Z1-1` |
| `E_PARAMS` | 参数缺失/类型错/取值不合理 | 补齐 19 参数并核对起点水头 |
| `E_NODE_HH_ZERO_FLOW` | 户数合计不符 / 零流量管段 | 开 `ensure_no_zero_flow` |
| `E_GCD_FORMAT` | `gcd.tsv` 读不了或列数不足 | 重新抽图 |
| `W_GCD_OUTLIER` | `gcd.tsv` 检出异常高程点 | 已建议清洗，核查零星点 |
| `E_EXCEL_FORMULA` | 有公式错误 / 缓存全 None | 跑 `verify_excel_com.py` |
| `E_EXCEL_MISMATCH` | 缺表 / 行数不符 / 汇总不符 | 同批重新生成计算书 |
