# 使用说明（DSH 版）—— water-pipe-hydraulics 技能包 v3

> 给同事看的"拿到技能包之后怎么办"。全程 10 分钟能上手，不需要懂 Python 内部实现。

---

## 一、这个包是干什么的

一句话：**你给它一张管立德 CAD 的供水管网 `.dwg`，它还你一份能直接导入 3D 水力工作台的管网模型 + 一份全动态公式的水力计算书。**

具体交付两样东西：

1. `network_model.json` —— 3D 工作台直接拖进去就能用的管网模型；
2. `××_供水管网水力计算书.xlsx` —— 6 张表，所有计算列都是活的公式，改参数自动重算。

外加一份 `handoff_check_report.json` 安检报告。**这份报告的 `status` 必须是 `"PASS"`，否则文件不能交付。**

---

## 二、装到 DSH 里（3 分钟）

### 2.1 获取目录结构

本技能包位于仓库的 `skills/water-pipe-hydraulics/` 目录，完整结构如下：

```
skills/water-pipe-hydraulics/
├── SKILL.md                              ← 技能规范与五步 SOP
├── docs/
│   ├── 使用说明_DSH版.md                 ← 就是本文件
│   └── DSH_DeepSeek提示词_单文件版_v3.md ← 粘给 DeepSeek 的那份
├── references/
├── templates/
└── scripts/
```

### 2.2 放到 DSH 的技能目录

把整个 `water-pipe-hydraulics/` 文件夹完整复制到 DSH 的技能根目录，例如：

```
D:\DSH\skills\water-pipe-hydraulics\
```

放好后 `SKILL.md` 应该在这个位置：`D:\DSH\skills\water-pipe-hydraulics\SKILL.md`。

> 目录名建议就用 `water-pipe-hydraulics`，不要改成中文名——`SKILL.md` 里的 `name` 字段要跟目录名对得上。

### 2.3 装依赖（一次性）

打开命令行（PowerShell 或 cmd 都行），执行：

```bash
pip install numpy matplotlib xlsxwriter openpyxl pywin32
```

| 包 | 用途 | 缺了会怎样 |
| :--- | :--- | :--- |
| `numpy` + `matplotlib` | 高程 TIN 三角网插值 | 建模步骤报错，提示装这两个包 |
| `xlsxwriter` | 生成 Excel 计算书 | 出表步骤报错 |
| `openpyxl` | 校验 Excel 公式缓存 | 带 `--excel` 的门禁报"缺少 openpyxl" |
| `pywin32` | 调 Excel/WPS 做 COM 重算 | 终验步骤报"缺少 pywin32" |

另外需要本机装有 **Excel 或 WPS 表格**（COM 重算要用）+ **AutoCAD 2018 及以上**（抽图要用 `accoreconsole.exe`）。

### 2.4 验证装好了

```bash
python D:\DSH\skills\water-pipe-hydraulics\scripts\validate_handoff.py --help
```

能打印出中文帮助就说明脚本可运行。

---

## 三、跑一遍完整流程（5 步）

假设你的项目在 `E:\项目\某某村\`，图纸是 `E:\项目\某某村\某某村管网.dwg`。

### 第 1 步：抽图（只读，不动原图）

```bash
python D:\DSH\skills\water-pipe-hydraulics\scripts\extract_cad_readonly.py ^
  --dwg "E:\项目\某某村\某某村管网.dwg" ^
  --out "E:\项目\某某村\raw_cad"
```

跑完看输出末尾的"提取摘要"，**`nodes.jsonl` 和 `pipes.jsonl` 必须都不是 0 行**。

如果某个是 0 行，脚本会骂你（中文警告）+ 列出图里前 20 个高频图层名。照着重跑：

```bash
python D:\DSH\skills\water-pipe-hydraulics\scripts\extract_cad_readonly.py ^
  --dwg "E:\项目\某某村\某某村管网.dwg" ^
  --out "E:\项目\某某村\raw_cad" ^
  --node-layer "给水节点" ^
  --pipe-layer "给水主管" ^
  --hh-layer "户数数字"
```

### 第 2 步：跟业主/设计核对参数

把这几项问清楚（缺一项都别往下走）：

- 起点是哪个井（比如 `JSFM-1`）、水源池水位/起点水压标高是多少米；
- 服务人口多少、总户数多少；
- 用水定额（一般 130 L/(人·d)）、漏损率（10%）、未预见率（8%）、时变化系数（2.0）；
- 覆土厚度（一般 1.0 m）；
- 主干到哪个井结束（不确定的话让脚本自动判定）。

> ⚠️ 如果资料上已经写了"最高日供水规模 137.6 m³/d"，**不要再乘 1.3 的日变化系数**，
> 那个数已经含了。再乘一遍流量会大 30%。

### 第 3 步：填配置（就填这一个文件）

复制模板：

```
D:\DSH\skills\water-pipe-hydraulics\templates\project_input.template.json
```

到你的项目目录，改名 `project_input.json`，然后填。最省事的办法是**直接看山区示范村示例**：

```
D:\DSH\skills\water-pipe-hydraulics\templates\example_demo_village_input.json
```

照着改 `project_name`、`raw_cad_dir`、`output_dir`、`params` 里的数字、`root_node_number`，
其余保持默认即可。

关键几条：
- `params` 里的 19 个键**一个都不能删**；
- `output_dir` 不能和 `raw_cad_dir` 一样；
- 路径里用双反斜杠 `\\` 或正斜杠 `/`。

### 第 4 步：一键建库 + 出表

```bash
python D:\DSH\skills\water-pipe-hydraulics\scripts\build_network_model.py ^
  --config "E:\项目\某某村\project_input.json" --with-excel
```

跑完看 `output_dir` 里多了 4 个文件：

| 文件 | 干什么用 |
| :--- | :--- |
| `network_model.json` | 拖给 3D 工作台 |
| `build_summary.json` | 建库摘要（多少人多少户、插了几个补充末端、主干多长） |
| `某某村_供水管网水力计算书.xlsx` | 给人看的计算书 |
| `handoff_check_report.json` | 安检报告 |

**最后一行打印 `[门禁] PASS` 才算成功。** 如果是 `FAIL`，它会一条条列中文原因和怎么改，
照着改配置再跑一次即可（不用改脚本）。

### 第 5 步：COM 重算 + 双门禁终验（最关键的一步）

```bash
python D:\DSH\skills\water-pipe-hydraulics\scripts\verify_excel_com.py ^
  "E:\项目\某某村\out\某某村_供水管网水力计算书.xlsx" ^
  --model "E:\项目\某某村\out\network_model.json" ^
  --raw-cad "E:\项目\某某村\raw_cad" ^
  --report "E:\项目\某某村\out\handoff_check_report.json"
```

这一步做了三件事：
1. 打开 Excel（或 WPS）把整个工作簿强制重算一遍，扫全部工作表有没有 `#REF!` 之类的错误；
2. 把算出来的结果**存成缓存值**（不存的话下一个校验读不到数字）；
3. 自动再跑一次交接门禁，把 JSON 和 Excel 一起验。

**只有终端最后打印 `[放行] ... 准予交付`、且退出码是 0，才算过。**

---

## 四、过了之后怎么交付

给用户这几样：

1. `network_model.json`
2. `××_供水管网水力计算书.xlsx`（必须是第 5 步跑完之后的，缓存已存）
3. `handoff_check_report.json`（`status` 是 `"PASS"`）
4. `build_summary.json`
5. 一段中文说明，至少写清：节点数、管段数、末端数、总户数、人口、最高日规模、峰值流量、
   主干终点与长度、插了几个补充末端、有哪些 warning。

---

## 五、把模型拖进 3D 工作台

假设工作台在 `D:\workbench\`：

```bash
python D:\workbench\build_workbench_bundle.py ^
  --model "E:\项目\某某村\out\network_model.json" ^
  --raw-cad "E:\项目\某某村\raw_cad" ^
  --name "某某村供水管网" ^
  --out "D:\workbench\data\workbench_bundle.json"
```

然后打开工作台网页/程序，就能看到：

- 3D 管网走向（按真实折点画，不是直线）；
- 地形走廊剖面、覆土深度、凸起/凹陷隐患点；
- 压力分区、动/静双工况水头；
- 水锤初筛。

> 如果工作台报"缺少必要拓扑字段"，说明你给的 `network_model.json` 不是本技能包生成的
> （或被人手改过）。**回到第 4 步重跑，不要手改 JSON。**

---

## 六、常见问题（FAQ）

**Q1：抽图抽出来是 0 行怎么办？**
A：看脚本打印的图层清单，找到真实的节点/管段图层名，用 `--node-layer` / `--pipe-layer` 重跑。
多数设计院的图层名不是标准的"给水节点/给水主管"。

**Q2：门禁报 `E_NODE_HH_ZERO_FLOW`（零流量管段）？**
A：检查 `households.ensure_no_zero_flow` 是不是 `true`（默认就是）。
如果是，还报错，说明 CAD 里的散户太少，覆盖不到所有末端——把 `total_hh` 调小，
或在 `node_hh_overrides` 里手工给几个末端补户数。

**Q3：门禁报 `E_PIPE_DE_SDR`（管径不在国标）？**
A：图纸里可能写了非标管径（比如 `De75` 对但 `De80` 不对）。用
`pipe_sizing.pipe_de_overrides` 指定成标准值，键名写 `"上游编号->下游编号"` 或 CAD 句柄。

**Q4：门禁报 `E_PARAMS`（起点水头太低）？**
A：`start_hgl_m` 必须高于起点地面高程 `final_elev`。查一下起点井的地面高程是多少，
把水池水位填对。

**Q5：Excel 里全是 `#VALUE!`？**
A：多半是某段管径配错了 SDR（国标表里查不到，返回 `—`）。
看 `handoff_check_report.json` 里的 `E_PIPE_DE_SDR` 提示，改 `pipe_de_overrides` 重跑。

**Q6：Excel 打开发现数字都是 0 或空？**
A：你没跑第 5 步的 COM 重算。`xlsxwriter` 只写公式不写结果，必须靠 Excel/WPS 算一遍并保存。

**Q7：能改脚本吗？**
A：**不能改 `validate_handoff.py`。** 觉得哪条校验不合理，找维护者反馈。
配置类问题全部通过 `project_input.json` 解决。

**Q8：技能包目录里含测试缓存或临时文件吗？**
A：不含。技能包仅收录标准目录树（`SKILL.md`、`docs/`、`references/`、`templates/`、`scripts/`），运行产生的计算成果与自检报告均写入你配置中指定的 `output_dir`。

---

## 七、一句话总结

> **抽图 → 对参数 → 填 config → 跑 build → 跑 verify。**
> 前两步是人的活，中间两步是脚本的活，最后一步是安检。
> 安检不过，什么都不交。
