# 供水管网 3D 水力工作台 (Water Network 3D Hydraulic Workbench)

[![Version](https://img.shields.io/badge/version-v1.7-2563eb.svg)](./使用说明.md)
[![Python](https://img.shields.io/badge/python-3.9%2B-3776ab.svg)](./requirements.txt)
[![License: MIT](https://img.shields.io/badge/License-MIT-16a34a.svg)](./LICENSE)
[![Standard](https://img.shields.io/badge/GB%2FT%2050265--2022-MOC%20水锤校核-f59e0b.svg)](#核心功能)
[![Zero GDAL](https://img.shields.io/badge/GIS-零%20GDAL%20%2F%20pyproj%20依赖-0ea5e9.svg)](#核心功能)

> 面向山区/农村及城镇树状供水管网的 **一体化 3D 地形可视化、实时水力调参归因、国标施工图级 CAD 纵断面成套出图、GB/T 50265-2022 一维特征线法（1D MOC）水锤仿真与真动态公式 Excel 回灌工作台**。

![供水管网 3D 水力工作台界面预览](docs/images/workbench-preview.png)

---

## 核心功能

### 1. 3D 真山体 TIN 地形与多源高清卫星底图
- **管廊带状 TIN 地形建模**：基于 CAD 高程点（`gcd.tsv`）与管网节点实测高程自动构建高保真三维三角网，自动剔除孤立异常尖刺点，并支持 **3D 透视 / 2D 正交平面** 一键切换。
- **零 GDAL / pyproj 多源卫星底图引擎**：纯 NumPy 实现 CGCS2000 高斯-克吕格正反算与 Web 墨卡托双线性正射重采样，支持 **Esri 卫星影像**、**第三方 `.ovmap` 自定义图源**（常规 HTTP/HTTPS 协议解析、全占位符模板、512px 父瓦片象限裁剪去重）、**自定义 XYZ/TMS 模板** 与 **本地 GeoTIFF / 世界文件**。
- **高精度 `WGS84 → GCJ-02` 自动纠偏**：对高德、腾讯、国内谷歌等火星坐标图源在瓦片计算与正射重采样阶段自动逐像素纠偏，与工程管网亚米级重合；支持 `ΔX / ΔY` 米级实时微调与源目录原始瓦块本地缓存。

### 2. 实时水力求解、渐变视图与瓶颈定位
- **前后端同构 Float64 水力内核**：浏览器端 `web/solver.js` 与后端权威引擎 `engine/hydraulics.py` 公式与累加顺序完全一致（精度误差 `≤ 1e-12`），改管径、加减压阀、调户数、调起点水头实现毫秒级重算。
- **动/静双工况与四态减压设施**：一键切换「最高时动水压 / 零流量静水压」及「校核模式（冻结 SDR）/ 设计模式（自动切换 SDR）」，支持无减压 / 定出口自由水头 / 固定压降 / 减压池四态节点减压。
- **自由水头连续渐变 + 40 m 幕墙参考线 + 每延米水损瓶颈**：
  - 自由水头着色支持「分段 / 连续渐变」切换并兼容自定义调色板；
  - 3D 立体 HGL 幕墙与 2D 纵断面同步绘制可调参考水头虚线（默认 `40 m`）；
  - 沿程水损 Top 5 按 **每延米水损 `m/m (‰)`（水力坡降）** 降序排序，精准定位高坡降卡脖子管段。

### 3. Shapley 因果归因与 `Ctrl+S` 方案持久化
- **改动影响聚光灯 Diff**：一键凸显改动源头 3D 发光信标柱、直接下游子树与干管牵连支管，量化展示各片区受影响户数与水头变化。
- **改动组 Shapley 归因拆解**：针对多处同步调参场景，自动按博弈论 Shapley 值拆解每项调参对任意目标节点水头的独立贡献。
- **片区管理与方案持久化**：支持导入 `.dxf` / `.dwg` / `.json` 闭合边界线自动划片区；支持 `Ctrl+S` 快捷保存与多套调参方案快照切换。

### 4. 国标施工图级 CAD 纵断面成套出图
- **A2 / A3 自动分幅与全网互斥排布**：主管首行连续出图，全部支管按分叉桩号升序换行排布，全网 **0 重复、0 遗漏**。
- **施工图级制图细节**：双段断开斑马标尺、节点真实平面投影简图（含支管方位红线与流向箭头）、连续同值管径/管材自动合并、自动识别陡坡缓调竖向比例防出框。
- **原生 DWG 与 DXF 优雅降级**：本机安装 AutoCAD 时无头调用 `accoreconsole.exe` 输出原生 `.dwg`；未安装 AutoCAD 的环境自动降级输出完全同款分层的标准 `.dxf`。

### 5. GB/T 50265-2022 1D MOC 水锤校核与最短关阀时间反算
- **一维特征线法（1D MOC）阀间段瞬态仿真**：支持线性关阀、两阶段缓闭阀（10.4.4 条）、复合式空气阀/真空破坏阀与水锤泄压阀防护试算，并支持「防护前 vs 防护后」双图同屏对比。
- **重力自流 / 泵站压力输水双口径判据**：自动按沿程稳态工作压力或指定水泵额定压力执行 `1.5×` 升压比、`PN` 承压与海拔修正汽化负压红线校核。
- **单段 & 全网最短安全关闭时间反算**：一键反算单段或全网全部相邻阀间段最短安全关阀时间，自动定位全网最不利控制段并导出 4 表 + 2 图专项 Excel 计算书。

### 6. 真·全动态公式 Excel 回灌与离线 HTML 分享
- **零硬编码真公式回灌**：严格校验 `baseline_hash` 防方案错配，导出包含 7 张工作表的动态公式计算书；Windows 环境下可选调用本机 Excel / WPS COM 执行强制重算与 `0` 公式报错、`≤ 1e-12` 逐行精度门禁校验。
- **单文件离线 HTML 打包**：一键将当前管网、地形与调参方案打包为单个 `.html` 文件，发送给甲方或评审专家双击浏览器即可 3D 交互查看。
- **交接契约 v2.0 严格导入门禁**：支持通过网页或 CLI 导入自定义供水管网项目，导入前自动执行数据完整性与几何保真校验。

---

## 快速开始（3 步启动）

> **环境要求**：Python **3.9+**，现代浏览器（Chrome / Edge / Firefox）。

### 1. 克隆仓库并安装依赖

```bash
git clone https://github.com/pengfeiy913-crypto/water-network-3d-workbench.git
cd water-network-3d-workbench
pip install -r requirements.txt
```

> 注：`pywin32` 仅在 Windows 下用于回灌 Excel 时触发本机 Excel/WPS COM 自动重算门禁，为可选项；Linux / macOS 环境下安装时会自动跳过，所有水力计算、3D 可视化、DXF 纵断面、MOC 水锤与 Excel 生成均可正常运行。

### 2. 启动工作台服务

- **Windows 一键启动**：直接双击根目录下的 [`启动3D水力工作台.bat`](./启动3D水力工作台.bat)（自动检测 Python 环境并打开浏览器）。
- **跨平台命令行启动**：

```bash
python server.py --open-browser
```

服务默认监听 `http://127.0.0.1:18765/`（若端口被占用将自动顺延至 `18766~18780`）。

### 3. 浏览器交互体验

打开浏览器即可立即体验内置的 **「山区示范村」350 节点 / 349 管段 / 478 户** 脱敏演示工程，详细操作指引请参阅 [`使用说明.md`](./使用说明.md)。

---

## 🧩 上游前置建模技能包（`skills/water-pipe-hydraulics`）

本仓库内置上游前置技能包 [`skills/water-pipe-hydraulics`](./skills/water-pipe-hydraulics/SKILL.md)，用于将管立德（Guanlide）CAD 供水管网 `.dwg` 图纸标准化转化为符合 **交接契约 v2.0** 的管网模型与全动态公式计算书，与下游 3D 工作台无缝衔接，构成从 **CAD 图纸到 3D 交互分析与出图** 的完整端到端工作流：

```text
CAD 管网图纸 (.dwg)
  │
  ▼  1. CAD 只读提取 (skills/water-pipe-hydraulics/scripts/extract_cad_readonly.py)
        调用 accoreconsole.exe /readonly 无头抽取节点、管段折点、线侧标注、户数与 GCD 高程点
  │
  ▼  2. 拓扑与水力建模 (skills/water-pipe-hydraulics/scripts/build_network_model.py)
        读取极简配置 project_input.json，完成树状拓扑建树、欧拉序编码、TIN 高程插值、户数保真分配与水力求解
  │
  ├──▶ 3. 动态公式 Excel 计算书 (skills/water-pipe-hydraulics/scripts/export_excel_book.py)
  │       同源输出 6 表全动态公式水力计算书（可选 verify_excel_com.py 执行本机 Excel/WPS COM 重算）
  │
  ▼  4. 交接契约 v2.0 门禁校验 (skills/water-pipe-hydraulics/scripts/validate_handoff.py)
        机械执行 17 类硬门禁（拓扑无环、verts 保真、长度口径、欧拉序嵌套、国标壁厚、零流量与 Excel 联动校验）
        仅当 handoff_check_report.json 返回 status == "PASS" 才准予放行
  │
  ▼  5. 3D 水力工作台 (build_workbench_bundle.py → server.py)
        打包导入 network_model.json 与 raw_cad，启动 3D 地形可视化、实时调参归因、A2/A3 纵断面出图与 1D MOC 水锤校核
```

### 上游前置建模快速命令

```bash
# 1. 只读抽取 CAD 图纸要素（绝不修改原 DWG）
python skills/water-pipe-hydraulics/scripts/extract_cad_readonly.py \
  --dwg "./demo_cad/network.dwg" --out "./demo_cad/raw_cad"

# 2. 基于配置模板（参考 templates/example_demo_village_input.json）建库 + 导出 6 表动态 Excel + 自动门禁校验
python skills/water-pipe-hydraulics/scripts/build_network_model.py \
  --config "./project_input.json" --with-excel

# 3. （Windows 可选）调用本机 Excel / WPS COM 强制重算缓存并执行 JSON + Excel 联合终验
python skills/water-pipe-hydraulics/scripts/verify_excel_com.py \
  "./output/demo_village_v1/山区示范村_供水管网水力计算书.xlsx" \
  --model "./output/demo_village_v1/network_model.json" \
  --raw-cad "./demo_cad/raw_cad" \
  --report "./output/demo_village_v1/handoff_check_report.json"

# 4. 打包导入 3D 水力工作台并启动服务
python build_workbench_bundle.py \
  --model "./output/demo_village_v1/network_model.json" \
  --raw-cad "./demo_cad/raw_cad" --name "山区示范村供水管网" \
  --out "./data/workbench_bundle.json"
python server.py --open-browser
```

- **核心文档入口**：
  - 技能规范与五步 SOP：[`skills/water-pipe-hydraulics/SKILL.md`](./skills/water-pipe-hydraulics/SKILL.md)
  - 交接契约 v2.0 规范：[`skills/water-pipe-hydraulics/references/handoff_contract_v2.md`](./skills/water-pipe-hydraulics/references/handoff_contract_v2.md)
  - 工程踩坑与排错手册：[`skills/water-pipe-hydraulics/references/pitfalls.md`](./skills/water-pipe-hydraulics/references/pitfalls.md)
  - 配置模板与脱敏示例：[`project_input.template.json`](./skills/water-pipe-hydraulics/templates/project_input.template.json) / [`example_demo_village_input.json`](./skills/water-pipe-hydraulics/templates/example_demo_village_input.json)
  - AI 助手实战提示词与上手指南：[`DSH_DeepSeek提示词_单文件版_v3.md`](./skills/water-pipe-hydraulics/docs/DSH_DeepSeek提示词_单文件版_v3.md) / [`使用说明_DSH版.md`](./skills/water-pipe-hydraulics/docs/使用说明_DSH版.md)

---

## 目录结构

```text
water-network-3d-workbench/
├── README.md                          # 项目说明（本文件）
├── LICENSE                            # MIT 开源许可证
├── 使用说明.md                         # 跨机使用手册与全功能操作指南
├── 启动3D水力工作台.bat                # Windows 一键启动脚本
├── requirements.txt                   # Python 依赖清单
├── server.py                          # 本地多项目 HTTP 服务与 REST API
├── build_workbench_bundle.py          # 通用 CLI 数据包构建工具
├── engine/                            # 核心算法引擎
│   ├── hydraulics.py                  # 权威水力求解、四态减压、片区与 Shapley 归因引擎
│   ├── terrain_tin.py                 # 管廊带状 TIN 地形构网与空间凸峰/深谷隐患审计
│   ├── basemap.py                     # 零 GDAL 多源卫星底图、.ovmap 解析与 GCJ-02 纠偏引擎
│   └── water_hammer.py                # GB/T 50265-2022 1D MOC 水锤仿真与关阀时间反算引擎
├── exporters/                         # 成果导出器
│   ├── excel_rebuilder.py             # 真·全动态公式 7 表 Excel 回灌与 COM 精度门禁
│   ├── profile_cad_blocks.py          # 国标纵断面 CAD 图层、样式、线型与图块库
│   ├── profile_cad_exporter.py        # A2/A3 全网成套纵断面 DXF / 原生 DWG 渲染器
│   ├── water_hammer_report_exporter.py# 4 表 + 2 图水锤专项计算书导出器
│   └── offline_html_exporter.py       # 单文件离线 3D 交互 HTML 打包器
├── importers/                         # 外部数据与契约门禁
│   ├── handoff_validator.py           # 交接契约 v2.0 严格导入校验器
│   └── zone_boundary_importer.py      # DXF / DWG / GeoJSON 闭合边界划片区导入器
├── web/                               # 纯本地前端界面（内置 Three.js，无需外网 CDN）
│   ├── index.html                     # 三联动工作台主界面
│   ├── app.js                         # 3D/2D 渲染、纵断面交互、底图控制与水锤可视化
│   ├── solver.js                      # 纯 JS Float64 实时同构水力内核
│   ├── styles.css                     # 工程暗色控制台样式
│   └── vendor/                        # 内置 Three.js 与 OrbitControls
├── data/                              # 内置脱敏演示工程与项目注册表
│   ├── workbench_bundle.json          # 「山区示范村」脱敏演示数据包
│   ├── projects/registry.json         # 本地项目注册表
│   └── basemap_cache/.gitkeep         # 底图合成缓存目录（已加入 .gitignore）
├── skills/                            # 上游前置建模与交接技能包
│   └── water-pipe-hydraulics/
│       ├── SKILL.md                   # 五步铁律 SOP 与交接红线说明
│       ├── docs/                      # AI 单文件提示词与 DSH 版上手指南
│       │   ├── DSH_DeepSeek提示词_单文件版_v3.md
│       │   └── 使用说明_DSH版.md
│       ├── references/                # 交接契约 v2.0、PE100 壁厚表与工程排错手册
│       │   ├── handoff_contract_v2.md
│       │   ├── gb_pe100_wall_thickness.md
│       │   └── pitfalls.md
│       ├── templates/                 # 极简配置模板与「山区示范村」脱敏示例配置
│       │   ├── project_input.template.json
│       │   └── example_demo_village_input.json
│       └── scripts/                   # 端到端前置建库、出表与硬门禁脚本
│           ├── extract_cad_readonly.py# AutoCAD 无头只读抽图脚本
│           ├── build_network_model.py # 配置驱动树状管网建模与水力求解引擎
│           ├── export_excel_book.py   # 同源 6 表全动态公式计算书生成器
│           ├── validate_handoff.py    # 交接契约 v2.0 硬门禁校验器
│           └── verify_excel_com.py    # 本机 Excel/WPS COM 重算与联合终验脚本
├── docs/images/                       # 文档配图目录
└── exports/.gitkeep                   # 导出成果输出目录（已加入 .gitignore）
```

---

## 内置演示数据说明

- 内置的 **「山区示范村」** 演示工程已彻底脱敏：所有真实地名与项目信息均已匿名化，全部平面绝对坐标已统一平移至虚拟演示原点 `(500000.0, 3000000.0)`，仅保留真实的相对几何拓扑、高程起伏与水力计算物理一致性，开箱即可完整演示 3D 地形、调参归因、A2 纵断面出图、MOC 水锤反算与 Excel 回灌全流程。

---

## 第三方地图图源与合规声明

1. **零预置影像与零密钥落盘**：本仓库**不包含**任何第三方卫星影像缓存瓦片、`.ovmap` 地图包或个人 API Key / Token。用户在前端加载的 `.ovmap` 图源配置与自定义 URL 参数仅保存在本机浏览器 `localStorage` 中，绝不写入服务端代码或仓库文件。
2. **协议合规边界**：`.ovmap` 解析器仅支持常规公开 HTTP/HTTPS 瓦片模板协议，**严格跳过** Google Earth 私有认证协议（`geauth` / `0x00030000`）。
3. **图源版权与使用规范**：使用 Esri、自定义 XYZ/TMS 或第三方 `.ovmap` 瓦片服务时，请自行遵守对应图源服务商的服务条款、配额限制与版权归属声明；严禁将受版权保护的在线影像瓦片违规抓取、二次分发或用于未经授权的商业用途。

---

## 开源许可

本项目基于 [MIT License](./LICENSE) 开源，欢迎水利、给排水及 GIS 领域开发者提交 Issue 与 Pull Request。
