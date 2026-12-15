/**
 * 供水管网 3D 水力工作台 — 纯 JS Float64 实时同构水力内核
 * 与 engine/hydraulics.py 及 engine/water_hammer.py 保持完全一致的公式与累加顺序。
 * 同时支持浏览器全局挂载 (window.PipeHydraulicSolver) 与 Node.js (module.exports)。
 */
(function (root, factory) {
  var api = factory();
  if (typeof module !== "undefined" && module.exports) {
    module.exports = api;
  }
  if (typeof root !== "undefined" && root) {
    root.PipeHydraulicSolver = api;
  }
})(typeof window !== "undefined" ? window : (typeof globalThis !== "undefined" ? globalThis : this), function () {
  "use strict";

  // =========================================================================
  // 1. 国标 PE100 给水管壁厚表 (GB/T 13663.2-2018) 与常量
  // =========================================================================
  var GB_WALL_THICKNESS = {
    20:   { "SDR26": null, "SDR21": null, "SDR17": null, "SDR13.6": null, "SDR11": 2.3 },
    25:   { "SDR26": null, "SDR21": null, "SDR17": null, "SDR13.6": 2.3,  "SDR11": 2.3 },
    32:   { "SDR26": null, "SDR21": null, "SDR17": 2.3,  "SDR13.6": 2.4,  "SDR11": 3.0 },
    40:   { "SDR26": null, "SDR21": 2.3,  "SDR17": 2.4,  "SDR13.6": 3.0,  "SDR11": 3.7 },
    50:   { "SDR26": 2.3,  "SDR21": 2.4,  "SDR17": 3.0,  "SDR13.6": 3.7,  "SDR11": 4.6 },
    63:   { "SDR26": 2.5,  "SDR21": 3.0,  "SDR17": 3.8,  "SDR13.6": 4.7,  "SDR11": 5.8 },
    75:   { "SDR26": 2.9,  "SDR21": 3.6,  "SDR17": 4.5,  "SDR13.6": 5.6,  "SDR11": 6.8 },
    90:   { "SDR26": 3.5,  "SDR21": 4.3,  "SDR17": 5.4,  "SDR13.6": 6.7,  "SDR11": 8.2 },
    110:  { "SDR26": 4.2,  "SDR21": 5.3,  "SDR17": 6.6,  "SDR13.6": 8.1,  "SDR11": 10.0 },
    125:  { "SDR26": 4.8,  "SDR21": 6.0,  "SDR17": 7.4,  "SDR13.6": 9.2,  "SDR11": 11.4 },
    140:  { "SDR26": 5.4,  "SDR21": 6.7,  "SDR17": 8.3,  "SDR13.6": 10.3, "SDR11": 12.7 },
    160:  { "SDR26": 6.2,  "SDR21": 7.7,  "SDR17": 9.5,  "SDR13.6": 11.8, "SDR11": 14.6 },
    180:  { "SDR26": 6.9,  "SDR21": 8.6,  "SDR17": 10.7, "SDR13.6": 13.3, "SDR11": 16.4 },
    200:  { "SDR26": 7.7,  "SDR21": 9.6,  "SDR17": 11.9, "SDR13.6": 14.7, "SDR11": 18.2 },
    225:  { "SDR26": 8.6,  "SDR21": 10.8, "SDR17": 13.4, "SDR13.6": 16.6, "SDR11": 20.5 },
    250:  { "SDR26": 9.6,  "SDR21": 11.9, "SDR17": 14.8, "SDR13.6": 18.4, "SDR11": 22.7 },
    280:  { "SDR26": 10.7, "SDR21": 13.4, "SDR17": 16.6, "SDR13.6": 20.6, "SDR11": 25.4 },
    315:  { "SDR26": 12.1, "SDR21": 15.0, "SDR17": 18.7, "SDR13.6": 23.2, "SDR11": 28.6 },
    355:  { "SDR26": 13.6, "SDR21": 16.9, "SDR17": 21.1, "SDR13.6": 26.1, "SDR11": 32.2 },
    400:  { "SDR26": 15.3, "SDR21": 19.1, "SDR17": 23.7, "SDR13.6": 29.4, "SDR11": 36.3 },
    450:  { "SDR26": 17.2, "SDR21": 21.5, "SDR17": 26.7, "SDR13.6": 33.1, "SDR11": 40.9 },
    500:  { "SDR26": 19.1, "SDR21": 23.9, "SDR17": 29.7, "SDR13.6": 36.8, "SDR11": 45.4 },
    560:  { "SDR26": 21.4, "SDR21": 26.7, "SDR17": 33.2, "SDR13.6": 41.2, "SDR11": 50.8 },
    630:  { "SDR26": 24.1, "SDR21": 30.0, "SDR17": 37.4, "SDR13.6": 46.3, "SDR11": 57.2 },
    710:  { "SDR26": 27.2, "SDR21": 33.9, "SDR17": 42.1, "SDR13.6": 52.2, "SDR11": 64.5 },
    800:  { "SDR26": 30.6, "SDR21": 38.1, "SDR17": 47.4, "SDR13.6": 58.8, "SDR11": 72.6 },
    900:  { "SDR26": 34.4, "SDR21": 42.9, "SDR17": 53.3, "SDR13.6": 66.2, "SDR11": 81.7 },
    1000: { "SDR26": 38.2, "SDR21": 47.7, "SDR17": 59.3, "SDR13.6": 72.5, "SDR11": 90.2 },
    1200: { "SDR26": 45.9, "SDR21": 57.2, "SDR17": 67.9, "SDR13.6": 88.2, "SDR11": null }
  };

  var SDR_ORDER = ["SDR26", "SDR21", "SDR17", "SDR13.6", "SDR11"];
  var SDR_PN_MPA = {
    "SDR26": 0.6,
    "SDR21": 0.8,
    "SDR17": 1.0,
    "SDR13.6": 1.25,
    "SDR11": 1.6
  };

  var PARAM_LABELS_ZH = {
    "start_hgl_m": "起点控制水压标高",
    "cover_m": "管顶覆土厚度",
    "ch": "海曾-威廉系数 Ch",
    "local_coeff": "局部水损系数",
    "pressure_threshold_m": "SDR11切换阈值",
    "population": "服务人口",
    "quota_l_cap_d": "居民用水定额",
    "leak_rate": "管网漏损率",
    "unforeseen_rate": "未预见用水率",
    "kh": "时变化系数 Kh",
    "fh_min": "欠压阈值",
    "fh_max": "末端高压阈值",
    "vel_min": "经济流速下限",
    "vel_max": "经济流速上限",
    "default_sdr": "默认承压等级",
    "high_sdr": "高压切换等级"
  };

  var PRV_MODE_LABELS_ZH = {
    "none": "未设减压",
    "fixed_outlet": "定出口减压阀",
    "fixed_drop": "固定压降阀",
    "break_tank": "减压池"
  };

  var DEFAULT_WH_PARAMS = {
    ep_mpa: 1000.0,
    kw_gpa: 2.1,
    rho: 1000.0,
    psi: 1.0,
    g: 9.81,
    cavitation_head_m: -8.0,
    pn_warn_ratio: 0.85,
    mid_surge_m: 20.0
  };

  var _topoWeakCache = typeof WeakMap !== "undefined" ? new WeakMap() : null;

  function _roundN(val, digits) {
    var p = Math.pow(10, digits);
    return Math.round((val + Number.EPSILON * (val >= 0 ? 1 : -1)) * p) / p;
  }

  function _fmtG(num) {
    return String(Number(num));
  }

  function _popcount(x) {
    var c = 0;
    while (x) {
      x &= x - 1;
      c++;
    }
    return c;
  }

  // =========================================================================
  // 2. 拓扑缓存与基础辅助函数
  // =========================================================================
  function _getTopoSource(bundle) {
    return bundle && bundle.topology ? bundle.topology : bundle;
  }

  function _buildTopologyCache(bundle) {
    if (_topoWeakCache && _topoWeakCache.has(bundle)) {
      return _topoWeakCache.get(bundle);
    }
    var topoSrc = _getTopoSource(bundle);
    var nodes = bundle.nodes;
    var pipes = bundle.pipes;
    var nNodes = nodes.length;
    var rootIdx = Number(topoSrc.root_idx);
    var orderedPis = topoSrc.ordered_pipe_rows.map(function (x) { return Number(x); });

    var pipeByPi = Object.create(null);
    for (var i = 0; i < pipes.length; i++) {
      pipeByPi[Number(pipes[i].pi)] = pipes[i];
    }

    var children = new Array(nNodes);
    var parentEdge = new Array(nNodes);
    var nodeToInPipe = new Array(nNodes);
    for (var ni = 0; ni < nNodes; ni++) {
      children[ni] = [];
      parentEdge[ni] = null;
      nodeToInPipe[ni] = null;
    }

    for (var idx = 0; idx < orderedPis.length; idx++) {
      var pi = orderedPis[idx];
      var p = pipeByPi[pi];
      var u = Number(p.u_dir);
      var v = Number(p.v_dir);
      var cl = Number(p.center_len);
      children[u].push([v, pi, cl]);
      parentEdge[v] = [u, pi, cl];
      nodeToInPipe[v] = pi;
    }

    // BFS 拓扑序（父严格在子前）
    var bfsOrder = [rootIdx];
    var head = 0;
    while (head < bfsOrder.length) {
      var curU = bfsOrder[head++];
      var chList = children[curU];
      for (var ci = 0; ci < chList.length; ci++) {
        bfsOrder.push(chList[ci][0]);
      }
    }
    var revBfsOrder = bfsOrder.slice().reverse();

    // 欧拉序 tin/tout
    var tin = new Int32Array(nNodes);
    var tout = new Int32Array(nNodes);
    if (topoSrc.tin && topoSrc.tout) {
      var tinKeys = Object.keys(topoSrc.tin);
      for (var tk = 0; tk < tinKeys.length; tk++) {
        var kInt = Number(tinKeys[tk]);
        tin[kInt] = Number(topoSrc.tin[tinKeys[tk]]);
      }
      var toutKeys = Object.keys(topoSrc.tout);
      for (var ok = 0; ok < toutKeys.length; ok++) {
        var okInt = Number(toutKeys[ok]);
        tout[okInt] = Number(topoSrc.tout[toutKeys[ok]]);
      }
    } else {
      var timer = 0;
      (function dfs(uNode) {
        timer += 1;
        tin[uNode] = timer;
        var ch = children[uNode];
        for (var c = 0; c < ch.length; c++) {
          dfs(ch[c][0]);
        }
        tout[uNode] = timer;
      })(rootIdx);
    }

    var leaves;
    if (topoSrc.leaves && topoSrc.leaves.length) {
      leaves = topoSrc.leaves.map(function (x) { return Number(x); });
    } else {
      leaves = [];
      for (var li = 0; li < nNodes; li++) {
        if (children[li].length === 0) leaves.push(li);
      }
    }
    var leavesSet = new Set(leaves);

    var nnToIdx = Object.create(null);
    for (var nIdx = 0; nIdx < nNodes; nIdx++) {
      nnToIdx[nodes[nIdx].node_number] = Number(nodes[nIdx].idx);
    }

    // 基准节点户数数组
    var baseNodeHh = new Int32Array(nNodes);
    var rawNodeHh = topoSrc.node_hh;
    if (rawNodeHh) {
      var hhKeys = Object.keys(rawNodeHh);
      for (var hk = 0; hk < hhKeys.length; hk++) {
        baseNodeHh[Number(hhKeys[hk])] = parseInt(rawNodeHh[hhKeys[hk]], 10) || 0;
      }
    } else {
      for (var n2 = 0; n2 < nNodes; n2++) {
        baseNodeHh[n2] = parseInt(nodes[n2].hh || 0, 10) || 0;
      }
    }

    var cache = {
      nNodes: nNodes,
      rootIdx: rootIdx,
      orderedPis: orderedPis,
      pipeByPi: pipeByPi,
      children: children,
      parentEdge: parentEdge,
      nodeToInPipe: nodeToInPipe,
      bfsOrder: bfsOrder,
      revBfsOrder: revBfsOrder,
      tin: tin,
      tout: tout,
      leaves: leaves,
      leavesSet: leavesSet,
      nnToIdx: nnToIdx,
      baseNodeHh: baseNodeHh,
      baseSdrs: null
    };

    if (_topoWeakCache) {
      _topoWeakCache.set(bundle, cache);
    }
    return cache;
  }

  function _resolveNodeIdx(key, nnToIdx, nNodes) {
    var idx;
    if (typeof key === "number" && Number.isInteger(key)) {
      idx = key;
    } else if (typeof key === "string") {
      var ks = key.trim();
      if (Object.prototype.hasOwnProperty.call(nnToIdx, ks)) {
        idx = nnToIdx[ks];
      } else {
        var parsed = Number(ks);
        if (!Number.isInteger(parsed) || ks === "") {
          throw new Error("无法识别的节点标识：" + key);
        }
        idx = parsed;
      }
    } else {
      throw new Error("不支持的节点键类型：" + typeof key);
    }
    if (idx < 0 || idx >= nNodes) {
      throw new Error("节点索引越界：" + idx + "（允许范围 0.." + (nNodes - 1) + "）");
    }
    return idx;
  }

  function _resolveWallThickness(de, sdrReq) {
    var row = GB_WALL_THICKNESS[de];
    if (!row) {
      throw new Error("国标壁厚表中不存在公称外径 De" + de + "，请选用标准 PE100 管径。");
    }
    if (!Object.prototype.hasOwnProperty.call(row, sdrReq)) {
      throw new Error("不支持的 SDR 等级：" + sdrReq + "（可选：" + SDR_ORDER.join(", ") + "）");
    }
    var w = row[sdrReq];
    if (w !== null && w !== undefined) {
      return { sdr: sdrReq, wall: Number(w), warn: null };
    }
    var idx = SDR_ORDER.indexOf(sdrReq);
    var cands = SDR_ORDER.slice(idx + 1).concat(SDR_ORDER.slice(0, idx).reverse());
    for (var i = 0; i < cands.length; i++) {
      var cand = cands[i];
      if (row[cand] !== null && row[cand] !== undefined) {
        return {
          sdr: cand,
          wall: Number(row[cand]),
          warn: "De" + de + " 无 " + sdrReq + " 国标规格，已自动适配为 " + cand
        };
      }
    }
    throw new Error("De" + de + " 在国标表中无任何可用壁厚规格。");
  }

  function _normalizePrvSpec(spec) {
    if (spec === null || spec === undefined) {
      return { mode: "none", value: 0.0 };
    }
    if (typeof spec !== "object") {
      throw new Error("节点减压配置必须为对象");
    }
    var mode = String(spec.mode || "none").trim();
    if (!Object.prototype.hasOwnProperty.call(PRV_MODE_LABELS_ZH, mode)) {
      throw new Error("不支持的减压设施模式 '" + mode + "'，仅支持：none / fixed_outlet / fixed_drop / break_tank");
    }
    if (mode === "none") {
      return { mode: "none", value: 0.0 };
    }
    var defaultVal = mode === "break_tank" ? 2.0 : 0.0;
    var rawVal = spec.value;
    var val = (rawVal === undefined || rawVal === null || rawVal === "") ? defaultVal : Number(rawVal);
    if (!Number.isFinite(val)) {
      throw new Error("减压设施设定值必须是有限数字");
    }
    if (mode === "fixed_drop" && val < 0.0) {
      throw new Error("固定压降模式压降值不能为负：" + val);
    }
    return { mode: mode, value: val };
  }

  function _applyNodePrv(hglIn, pipeElev, groundElev, prvSpec) {
    var mode = prvSpec.mode;
    var val = Number(prvSpec.value);
    if (mode === "none") {
      return { hglOut: hglIn, effDrop: 0.0, status: "未设减压", active: false, clamped: false };
    }
    if (mode === "fixed_outlet") {
      var targetHgl = pipeElev + val;
      if (hglIn > targetHgl) {
        return { hglOut: targetHgl, effDrop: hglIn - targetHgl, status: "正常减压", active: true, clamped: true };
      }
      return { hglOut: hglIn, effDrop: 0.0, status: "入口不足(全开)", active: false, clamped: false };
    }
    if (mode === "fixed_drop") {
      if (val === 0.0) {
        return { hglOut: hglIn, effDrop: 0.0, status: "固定压降(0m)", active: false, clamped: false };
      }
      return { hglOut: hglIn - val, effDrop: val, status: "固定压降", active: true, clamped: false };
    }
    if (mode === "break_tank") {
      var targetTankHgl = groundElev + val;
      if (hglIn >= targetTankHgl) {
        return { hglOut: targetTankHgl, effDrop: hglIn - targetTankHgl, status: "正常减压(减压池)", active: true, clamped: true };
      }
      return { hglOut: hglIn, effDrop: 0.0, status: "入口不足(进水受限)", active: false, clamped: false };
    }
    throw new Error("未知减压模式：" + mode);
  }

  function _extractBaselineSdrs(bundle, topo) {
    if (topo.baseSdrs) {
      return topo.baseSdrs;
    }
    var map = Object.create(null);
    var srcPipeHyd = null;
    if (bundle.baseline_results && bundle.baseline_results.dynamic && bundle.baseline_results.dynamic.pipe_hyd) {
      srcPipeHyd = bundle.baseline_results.dynamic.pipe_hyd;
    } else if (bundle.pipe_hyd) {
      srcPipeHyd = bundle.pipe_hyd;
    }
    if (srcPipeHyd) {
      var keys = Object.keys(srcPipeHyd);
      for (var i = 0; i < keys.length; i++) {
        map[Number(keys[i])] = String(srcPipeHyd[keys[i]].sdr);
      }
    } else {
      var res = solveHydraulics(bundle, null, "dynamic", "design");
      var pis = topo.orderedPis;
      for (var j = 0; j < pis.length; j++) {
        var pi = pis[j];
        map[pi] = res.pipe_hyd[pi].sdr;
      }
    }
    topo.baseSdrs = map;
    return map;
  }

  // =========================================================================
  // 3. 核心水力求解器 (动/静双工况 + 校核/设计双模式 + 节点减压设施)
  // =========================================================================
  function solveHydraulics(bundle, scenario, condition, mode) {
    var cond = condition || "dynamic";
    var md = mode || "check";
    if (cond !== "dynamic" && cond !== "static") {
      throw new Error("不支持的工况 condition='" + cond + "'，应为 'dynamic' 或 'static'");
    }
    if (md !== "check" && md !== "design") {
      throw new Error("不支持的模式 mode='" + md + "'，应为 'check' 或 'design'");
    }

    var scen = scenario || {};
    var topo = _buildTopologyCache(bundle);
    var nodes = bundle.nodes;
    var nNodes = topo.nNodes;
    var rootIdx = topo.rootIdx;
    var children = topo.children;
    var orderedPis = topo.orderedPis;
    var pipeByPi = topo.pipeByPi;
    var nnToIdx = topo.nnToIdx;
    var leavesSet = topo.leavesSet;

    // 3.1 合并全局参数
    var baseParams = bundle.params;
    var params = Object.assign({}, baseParams);
    var gp = scen.global_params;
    if (gp) {
      var gpKeys = Object.keys(gp);
      for (var gpi = 0; gpi < gpKeys.length; gpi++) {
        var gk = gpKeys[gpi];
        if (gp[gk] !== undefined && gp[gk] !== null) {
          params[gk] = gp[gk];
        }
      }
    }

    var population = Number(params.population);
    var baseTotalHh = Number(baseParams.total_hh);
    var quota = Number(params.quota_l_cap_d);
    var leakRate = Number(params.leak_rate);
    var unforeseenRate = Number(params.unforeseen_rate);
    var kh = Number(params.kh);
    var coverM = Number(params.cover_m);
    var startHglM = Number(params.start_hgl_m);
    var ch = Number(params.ch);
    var localCoeff = Number(params.local_coeff);
    var pThresh = Number(params.pressure_threshold_m);
    var defaultSdr = String(params.default_sdr || "SDR17");
    var highSdr = String(params.high_sdr || "SDR11");
    var velMin = params.vel_min !== undefined ? Number(params.vel_min) : 0.3;
    var velMax = params.vel_max !== undefined ? Number(params.vel_max) : 0.8;
    var fhMin = params.fh_min !== undefined ? Number(params.fh_min) : 16.0;
    var fhMax = params.fh_max !== undefined ? Number(params.fh_max) : 40.0;

    var popPerHh = (params.pop_per_hh !== undefined && params.pop_per_hh !== null)
      ? Number(params.pop_per_hh)
      : (population / baseTotalHh);

    var qPerHhLs = (popPerHh * quota * (1.0 + leakRate) * (1.0 + unforeseenRate) * kh) / 86400.0;

    // 3.2 节点户数覆盖 + 自底向上 O(N) 累加子树户数
    var nodeHh = new Int32Array(topo.baseNodeHh);
    var hhOv = scen.node_hh_overrides;
    if (hhOv) {
      var hhKeys = Object.keys(hhOv);
      for (var hi = 0; hi < hhKeys.length; hi++) {
        var ni = _resolveNodeIdx(hhKeys[hi], nnToIdx, nNodes);
        var iv = parseInt(hhOv[hhKeys[hi]], 10);
        if (!Number.isFinite(iv) || iv < 0) {
          throw new Error("节点 " + nodes[ni].node_number + " 户数不能为负：" + hhOv[hhKeys[hi]]);
        }
        nodeHh[ni] = iv;
      }
    }

    var subHh = new Int32Array(nodeHh);
    var revBfs = topo.revBfsOrder;
    for (var ri = 0; ri < revBfs.length; ri++) {
      var uNode = revBfs[ri];
      var sSum = nodeHh[uNode];
      var chU = children[uNode];
      for (var ci = 0; ci < chU.length; ci++) {
        sSum += subHh[chU[ci][0]];
      }
      subHh[uNode] = sSum;
    }

    var totalHh = subHh[rootIdx];
    var effPopulation = popPerHh * totalHh;
    var qDayM3 = effPopulation * quota * (1.0 + leakRate) * (1.0 + unforeseenRate) / 1000.0;
    var qAvgHM3 = qDayM3 / 24.0;

    // 3.3 管段参数覆盖与节点 PRV 解析
    var pipeOv = Object.create(null);
    var rawPipeOv = scen.pipe_overrides;
    if (rawPipeOv) {
      var pKeys = Object.keys(rawPipeOv);
      for (var pk = 0; pk < pKeys.length; pk++) {
        var piKey = Number(pKeys[pk]);
        if (!pipeByPi[piKey]) {
          throw new Error("无效的管段索引 pi=" + piKey);
        }
        pipeOv[piKey] = rawPipeOv[pKeys[pk]] || {};
      }
    }

    var nodePrvs = Object.create(null);
    var prvConfiguredCount = 0;
    var rawPrvs = scen.node_prvs;
    if (rawPrvs) {
      var prvKeys = Object.keys(rawPrvs);
      for (var vk = 0; vk < prvKeys.length; vk++) {
        var pNi = _resolveNodeIdx(prvKeys[vk], nnToIdx, nNodes);
        var norm = _normalizePrvSpec(rawPrvs[prvKeys[vk]]);
        if (norm.mode !== "none") {
          if (!nodePrvs[pNi]) prvConfiguredCount++;
          nodePrvs[pNi] = norm;
        }
      }
    }

    // 3.4 管段有效管径与节点管中心高程
    var pipeDe = Object.create(null);
    for (var oi = 0; oi < orderedPis.length; oi++) {
      var opi = orderedPis[oi];
      var ovObj = pipeOv[opi];
      var deVal = (ovObj && ovObj.de !== undefined && ovObj.de !== null)
        ? parseInt(ovObj.de, 10)
        : parseInt(pipeByPi[opi].de, 10);
      if (!GB_WALL_THICKNESS[deVal]) {
        throw new Error("管段 pi=" + opi + " 的管径 De" + deVal + " 不在国标壁厚表中。");
      }
      pipeDe[opi] = deVal;
    }

    var rootOutPi = children[rootIdx].length > 0 ? children[rootIdx][0][1] : null;
    var rootOutDe = rootOutPi !== null ? pipeDe[rootOutPi] : parseInt(params.root_out_de || 125, 10);

    var nodePipeElev = new Float64Array(nNodes);
    nodePipeElev[rootIdx] = Number(nodes[rootIdx].final_elev) - coverM - rootOutDe / 2000.0;
    for (var o2 = 0; o2 < orderedPis.length; o2++) {
      var pi2 = orderedPis[o2];
      var vDir = Number(pipeByPi[pi2].v_dir);
      nodePipeElev[vDir] = Number(nodes[vDir].final_elev) - coverM - pipeDe[pi2] / 2000.0;
    }

    // 3.5 check 模式基准 SDR
    var baseSdrs = md === "check" ? _extractBaselineSdrs(bundle, topo) : Object.create(null);

    // 3.6 自顶向下树状水力推进
    var isStatic = (cond === "static");
    var warnings = [];
    var nodeHyd = Object.create(null);
    var pipeHyd = Object.create(null);

    // 起点处理
    var rootGe = Number(nodes[rootIdx].final_elev);
    var rootPe = nodePipeElev[rootIdx];
    var rootPrvSpec = nodePrvs[rootIdx] || { mode: "none", value: 0.0 };
    var rHglIn = startHglM;
    var rFhIn = rHglIn - rootPe;
    var rPrv = _applyNodePrv(rHglIn, rootPe, rootGe, rootPrvSpec);
    var rFhOut = rPrv.hglOut - rootPe;
    var rGfhOut = rPrv.hglOut - rootGe;

    nodeHyd[rootIdx] = {
      idx: rootIdx,
      node_number: nodes[rootIdx].node_number,
      hh: nodeHh[rootIdx],
      sub_hh: subHh[rootIdx],
      demand_ls: isStatic ? 0.0 : nodeHh[rootIdx] * qPerHhLs,
      q_ls: isStatic ? 0.0 : subHh[rootIdx] * qPerHhLs,
      ground_elev: rootGe,
      pipe_elev: rootPe,
      hgl_in: rHglIn,
      fh_in: rFhIn,
      hgl: rPrv.hglOut,
      fh: rFhOut,
      gfh: rGfhOut,
      prv_mode: rootPrvSpec.mode,
      prv_value: rootPrvSpec.value,
      prv_status: rPrv.status,
      prv_active: rPrv.active,
      prv_clamped: rPrv.clamped,
      effective_drop: rPrv.effDrop,
      is_leaf: leavesSet.has(rootIdx),
      leaf_status: null,
      status: rFhOut < 0.0 ? "负压警告" : "起点正常"
    };

    var bfs = topo.bfsOrder;
    var chPow = Math.pow(ch, 1.852);
    for (var bi = 0; bi < bfs.length; bi++) {
      var u = bfs[bi];
      var nhU = nodeHyd[u];
      var hglU = nhU.hgl;
      var fhU = nhU.fh;
      var chEdges = children[u];

      for (var ei = 0; ei < chEdges.length; ei++) {
        var edge = chEdges[ei];
        var v = edge[0];
        var pi = edge[1];
        var cl = edge[2];

        var geV = Number(nodes[v].final_elev);
        var peV = nodePipeElev[v];
        var de = pipeDe[pi];
        var ov = pipeOv[pi] || {};
        var sdrManual = ov.sdr_manual ? String(ov.sdr_manual).trim() : "";

        var qLs = isStatic ? 0.0 : subHh[v] * qPerHhLs;
        var qM3s = qLs / 1000.0;

        var pRef = Math.max(fhU, hglU - peV);
        var sdrReq;
        if (sdrManual) {
          sdrReq = sdrManual;
        } else if (md === "check") {
          sdrReq = baseSdrs[pi] !== undefined ? baseSdrs[pi] : (pRef > pThresh ? highSdr : defaultSdr);
        } else {
          sdrReq = pRef > pThresh ? highSdr : defaultSdr;
        }

        var wt = _resolveWallThickness(de, sdrReq);
        var sdr = wt.sdr;
        var wall = wt.wall;
        if (wt.warn) {
          warnings.push("管段 pi=" + pi + " (" + nodes[u].node_number + "->" + nodes[v].node_number + "): " + wt.warn);
        }

        var diMm = de - 2.0 * wall;
        var diM = diMm / 1000.0;
        var halfDi = diM / 2.0;
        var area = Math.PI * (halfDi * halfDi);

        var vel, hf, hj, hw;
        if (qM3s > 0.0) {
          vel = qM3s / area;
          hf = 10.67 * cl * Math.pow(qM3s, 1.852) / (chPow * Math.pow(diM, 4.87));
          hj = hf * localCoeff;
          hw = hf + hj;
        } else {
          vel = 0.0;
          hf = 0.0;
          hj = 0.0;
          hw = 0.0;
        }

        var hglVIn = hglU - hw;
        var fhVIn = hglVIn - peV;

        var prvSpec = nodePrvs[v] || { mode: "none", value: 0.0 };
        var prvRes = _applyNodePrv(hglVIn, peV, geV, prvSpec);
        var hglVOut = prvRes.hglOut;
        var effDrop = prvRes.effDrop;
        var fhVOut = hglVOut - peV;
        var gfhVOut = hglVOut - geV;

        var velStatus;
        if (qLs <= 0.0) {
          velStatus = "无流量";
        } else if (vel < velMin) {
          velStatus = "偏低(<" + _fmtG(velMin) + ")";
        } else if (vel > velMax) {
          velStatus = "偏高(>" + _fmtG(velMax) + ")";
        } else {
          velStatus = "经济(" + _fmtG(velMin) + "~" + _fmtG(velMax) + ")";
        }

        var pnHeadM = SDR_PN_MPA[sdr] * 100.0;
        var pStatus;
        if (fhVOut < 0.0 || fhVIn < 0.0) {
          pStatus = "负压警告";
        } else if (Math.max(fhVIn, fhU) > pnHeadM) {
          pStatus = "超公称压力";
        } else {
          pStatus = "正常";
        }

        var isLeaf = leavesSet.has(v);
        var leafStatus = null;
        if (isLeaf) {
          if (fhVOut < fhMin) {
            leafStatus = "水头不足(<" + _fmtG(fhMin) + "m)";
          } else if (fhVOut > fhMax) {
            leafStatus = "水头偏高(>" + _fmtG(fhMax) + "m)";
          } else {
            leafStatus = "达标(" + _fmtG(fhMin) + "~" + _fmtG(fhMax) + "m)";
          }
        }

        nodeHyd[v] = {
          idx: v,
          node_number: nodes[v].node_number,
          hh: nodeHh[v],
          sub_hh: subHh[v],
          demand_ls: isStatic ? 0.0 : nodeHh[v] * qPerHhLs,
          q_ls: qLs,
          ground_elev: geV,
          pipe_elev: peV,
          hgl_in: hglVIn,
          fh_in: fhVIn,
          hgl: hglVOut,
          fh: fhVOut,
          gfh: gfhVOut,
          prv_mode: prvSpec.mode,
          prv_value: prvSpec.value,
          prv_status: prvRes.status,
          prv_active: prvRes.active,
          prv_clamped: prvRes.clamped,
          effective_drop: effDrop,
          is_leaf: isLeaf,
          leaf_status: leafStatus,
          status: pStatus
        };

        pipeHyd[pi] = {
          pi: pi,
          u_dir: u,
          v_dir: v,
          center_len: cl,
          de: de,
          q_ls: qLs,
          p_ref: pRef,
          sdr: sdr,
          sdr_manual: sdrManual,
          pn_mpa: SDR_PN_MPA[sdr],
          wall: wall,
          di_mm: diMm,
          vel: vel,
          vel_status: velStatus,
          hf: hf,
          hj: hj,
          hw: hw,
          hgl_u: hglU,
          fh_u: fhU,
          hgl_v_in: hglVIn,
          fh_v_in: fhVIn,
          prv_drop: effDrop,
          hgl_v: hglVOut,
          fh_v: fhVOut,
          gfh_v: gfhVOut,
          pe_v: peV,
          status: pStatus
        };
      }
    }

    // 3.7 全网统计摘要
    var minFh = Infinity, maxFh = -Infinity;
    var negativeNodes = 0, negativeHh = 0;
    var underpressureNodes = 0, underpressureHh = 0;
    var overpressureNodes = 0, overpressureHh = 0;
    var prvActiveCount = 0;

    for (var iN = 0; iN < nNodes; iN++) {
      var nh = nodeHyd[iN];
      var f = nh.fh;
      if (f < minFh) minFh = f;
      if (f > maxFh) maxFh = f;
      if (f < 0.0) { negativeNodes++; negativeHh += nodeHh[iN]; }
      if (f < fhMin) { underpressureNodes++; underpressureHh += nodeHh[iN]; }
      if (f > pThresh) { overpressureNodes++; overpressureHh += nodeHh[iN]; }
      if (nodePrvs[iN] && nh.prv_active) prvActiveCount++;
    }

    var leafMinFh = Infinity, leafMaxFh = -Infinity;
    var leafOk = 0, leafLow = 0, leafHigh = 0;
    var leaves = topo.leaves;
    for (var iL = 0; iL < leaves.length; iL++) {
      var lf = nodeHyd[leaves[iL]].fh;
      if (lf < leafMinFh) leafMinFh = lf;
      if (lf > leafMaxFh) leafMaxFh = lf;
      if (lf < fhMin) leafLow++;
      else if (lf > fhMax) leafHigh++;
      else leafOk++;
    }
    if (leaves.length === 0) { leafMinFh = 0.0; leafMaxFh = 0.0; }

    var exceedPnPipes = 0, sdr11Pipes = 0, sdr17Pipes = 0;
    var velZero = 0, velLow = 0, velEcon = 0, velHigh = 0;
    var minVel = Infinity, maxVel = -Infinity;
    for (var iP = 0; iP < orderedPis.length; iP++) {
      var ph = pipeHyd[orderedPis[iP]];
      if (ph.status === "超公称压力") exceedPnPipes++;
      if (ph.sdr === "SDR11") sdr11Pipes++;
      if (ph.sdr === "SDR17") sdr17Pipes++;
      if (ph.q_ls <= 0.0) velZero++;
      else if (ph.vel < velMin) velLow++;
      else if (ph.vel > velMax) velHigh++;
      else velEcon++;
      if (ph.vel < minVel) minVel = ph.vel;
      if (ph.vel > maxVel) maxVel = ph.vel;
    }
    if (orderedPis.length === 0) { minVel = 0.0; maxVel = 0.0; }

    var summary = {
      condition: cond,
      mode: md,
      node_count: nNodes,
      pipe_count: orderedPis.length,
      leaf_count: leaves.length,
      total_hh: totalHh,
      eff_population: effPopulation,
      pop_per_hh: popPerHh,
      q_day_m3: qDayM3,
      q_avg_h_m3: qAvgHM3,
      q_per_hh_ls: qPerHhLs,
      peak_q_ls: nodeHyd[rootIdx].q_ls,
      min_fh: minFh,
      max_fh: maxFh,
      leaf_min_fh: leafMinFh,
      leaf_max_fh: leafMaxFh,
      negative_nodes: negativeNodes,
      negative_hh: negativeHh,
      underpressure_nodes: underpressureNodes,
      underpressure_hh: underpressureHh,
      overpressure_nodes: overpressureNodes,
      overpressure_hh: overpressureHh,
      exceed_pn_pipes: exceedPnPipes,
      leaf_ok_count: leafOk,
      leaf_low_count: leafLow,
      leaf_high_count: leafHigh,
      sdr11_pipes: sdr11Pipes,
      sdr17_pipes: sdr17Pipes,
      vel_zero_pipes: velZero,
      vel_low_pipes: velLow,
      vel_econ_pipes: velEcon,
      vel_high_pipes: velHigh,
      min_vel: minVel,
      max_vel: maxVel,
      prv_configured_count: prvConfiguredCount,
      prv_active_count: prvActiveCount
    };

    return {
      condition: cond,
      mode: md,
      params: params,
      node_hyd: nodeHyd,
      pipe_hyd: pipeHyd,
      summary: summary,
      warnings: warnings
    };
  }

  // =========================================================================
  // 4. 三层片区分层 (拓扑支线 / 压力分区 / 自定义多边形边界)
  // =========================================================================
  function _pointInPolygon(px, py, poly) {
    var n = poly ? poly.length : 0;
    if (n < 3) return false;
    var inside = false;
    var j = n - 1;
    for (var i = 0; i < n; i++) {
      var xi = Number(poly[i][0]), yi = Number(poly[i][1]);
      var xj = Number(poly[j][0]), yj = Number(poly[j][1]);
      if (Math.min(xi, xj) - 1e-9 <= px && px <= Math.max(xi, xj) + 1e-9 &&
          Math.min(yi, yj) - 1e-9 <= py && py <= Math.max(yi, yj) + 1e-9) {
        var cross = Math.abs((px - xi) * (yj - yi) - (py - yi) * (xj - xi));
        if (cross <= 1e-7 * Math.max(1.0, Math.hypot(xj - xi, yj - yi))) {
          return true;
        }
      }
      if (((yi > py) !== (yj > py)) && (px < (xj - xi) * (py - yi) / (yj - yi + 1e-30) + xi)) {
        inside = !inside;
      }
      j = i;
    }
    return inside;
  }

  function _topBranchName(lineName) {
    if (!lineName || lineName === "主管") return "主管";
    return String(lineName).split("-")[0];
  }

  function computeZones(bundle, scenario, hydRes) {
    var scen = scenario || {};
    var topo = _buildTopologyCache(bundle);
    var nodes = bundle.nodes;
    var nNodes = topo.nNodes;
    var rootIdx = topo.rootIdx;
    var children = topo.children;
    var pipeByPi = topo.pipeByPi;
    var nodeToInPipe = topo.nodeToInPipe;
    var nnToIdx = topo.nnToIdx;
    var zoneNamesOv = Object.assign({}, scen.zone_names || {});

    var nodeHh = new Int32Array(nNodes);
    if (hydRes) {
      for (var i = 0; i < nNodes; i++) {
        nodeHh[i] = parseInt(hydRes.node_hyd[i].hh, 10) || 0;
      }
    } else {
      nodeHh.set(topo.baseNodeHh);
      var hhOv = scen.node_hh_overrides;
      if (hhOv) {
        var hk = Object.keys(hhOv);
        for (var h = 0; h < hk.length; h++) {
          var ni = _resolveNodeIdx(hk[h], nnToIdx, nNodes);
          nodeHh[ni] = parseInt(hhOv[hk[h]], 10) || 0;
        }
      }
    }

    // 层 1：拓扑支线
    var topoGroups = Object.create(null);
    var nodeToTopoZone = Object.create(null);
    var branchOrder = [];
    var bfs = topo.bfsOrder;
    for (var bi = 0; bi < bfs.length; bi++) {
      var u = bfs[bi];
      var inPi = nodeToInPipe[u];
      var lineName = inPi === null ? "主管" : String(pipeByPi[inPi].line_name || "主管");
      var topB = _topBranchName(lineName);
      var zid = "TOPO:" + topB;
      nodeToTopoZone[u] = zid;
      if (!topoGroups[zid]) {
        branchOrder.push(zid);
        var defName = topB === "主管" ? "主干管区" : (topB + " 支线片区");
        topoGroups[zid] = {
          zone_id: zid,
          layer: "topo_branch",
          branch_code: topB,
          default_name: defName,
          name: zoneNamesOv[zid] || zoneNamesOv[topB] || defName,
          node_idxs: [],
          pipe_pis: [],
          sub_lines: [],
          total_hh: 0
        };
      }
      var g = topoGroups[zid];
      g.node_idxs.push(u);
      if (inPi !== null) g.pipe_pis.push(inPi);
      if (g.sub_lines.indexOf(lineName) === -1) g.sub_lines.push(lineName);
      g.total_hh += nodeHh[u];
    }
    var topoBranches = branchOrder.map(function (id) { return topoGroups[id]; });

    // 层 2：压力分区
    var nodePrvs = Object.create(null);
    var rawPrvs = scen.node_prvs;
    if (rawPrvs) {
      var pks = Object.keys(rawPrvs);
      for (var pk = 0; pk < pks.length; pk++) {
        var pNi = _resolveNodeIdx(pks[pk], nnToIdx, nNodes);
        var norm = _normalizePrvSpec(rawPrvs[pks[pk]]);
        if (norm.mode !== "none") nodePrvs[pNi] = norm;
      }
    }

    var pzGroups = Object.create(null);
    var pzOrder = [];
    var nodeToPz = Object.create(null);
    var pzCounter = 0;

    function newPz(parentPzId, prvNodeIdx) {
      var idxNum = pzCounter++;
      var zId = "PZ-" + idxNum;
      var defNm, prvNn, prvMode, prvVal, prvSt;
      if (prvNodeIdx === null || prvNodeIdx === undefined) {
        defNm = zId + " (起点直供区)";
        prvNn = nodes[rootIdx].node_number;
        prvMode = "none";
        prvVal = 0.0;
        prvSt = "直供";
      } else {
        prvNn = nodes[prvNodeIdx].node_number;
        var sp = nodePrvs[prvNodeIdx];
        prvMode = sp.mode;
        prvVal = sp.value;
        defNm = zId + " (" + prvNn + " 减压区)";
        prvSt = hydRes ? hydRes.node_hyd[prvNodeIdx].prv_status : (PRV_MODE_LABELS_ZH[prvMode] || prvMode);
      }
      pzOrder.push(zId);
      pzGroups[zId] = {
        zone_id: zId,
        layer: "pressure_zone",
        default_name: defNm,
        name: zoneNamesOv[zId] || defNm,
        parent_zone_id: parentPzId,
        prv_node_idx: prvNodeIdx,
        prv_node_number: prvNn,
        prv_mode: prvMode,
        prv_value: prvVal,
        prv_status: prvSt,
        node_idxs: [],
        pipe_pis: [],
        total_hh: 0
      };
      return zId;
    }

    var rootPz = newPz(null, nodePrvs[rootIdx] ? rootIdx : null);
    (function dfsPz(uNode, curPz) {
      nodeToPz[uNode] = curPz;
      pzGroups[curPz].node_idxs.push(uNode);
      pzGroups[curPz].total_hh += nodeHh[uNode];
      var ch = children[uNode];
      for (var c = 0; c < ch.length; c++) {
        var vNode = ch[c][0];
        var piEdge = ch[c][1];
        if (nodePrvs[vNode]) {
          var childPz = newPz(curPz, vNode);
          pzGroups[curPz].pipe_pis.push(piEdge);
          dfsPz(vNode, childPz);
        } else {
          pzGroups[curPz].pipe_pis.push(piEdge);
          dfsPz(vNode, curPz);
        }
      }
    })(rootIdx, rootPz);

    var pressureZones = pzOrder.map(function (id) { return pzGroups[id]; });

    // 层 3：外部导入自定义边界片区
    var customZonesIn = scen.custom_zones || [];
    var customZones = [];
    var nodeToCustomZones = Object.create(null);
    for (var n3 = 0; n3 < nNodes; n3++) nodeToCustomZones[n3] = [];

    for (var ci = 0; ci < customZonesIn.length; ci++) {
      var cz = customZonesIn[ci];
      var czId = String(cz.id || ("CZ-" + (ci + 1)));
      var czDefName = String(cz.name || czId);
      var poly = cz.polygon || [];
      var matchedNodes = [];
      var hhSum = 0;
      for (var ndI = 0; ndI < nNodes; ndI++) {
        var nd = nodes[ndI];
        var ndIdx = Number(nd.idx);
        if (_pointInPolygon(Number(nd.x), Number(nd.y), poly)) {
          matchedNodes.push(ndIdx);
          nodeToCustomZones[ndIdx].push(czId);
          hhSum += nodeHh[ndIdx];
        }
      }
      customZones.push({
        zone_id: czId,
        layer: "custom_zone",
        default_name: czDefName,
        name: zoneNamesOv[czId] || czDefName,
        polygon: poly,
        node_idxs: matchedNodes,
        total_hh: hhSum
      });
    }

    return {
      topo_branches: topoBranches,
      pressure_zones: pressureZones,
      custom_zones: customZones,
      node_to_topo_zone: nodeToTopoZone,
      node_to_pressure_zone: nodeToPz,
      node_to_custom_zones: nodeToCustomZones
    };
  }

  // =========================================================================
  // 5. 解析灵敏度与多改动因果归因
  // =========================================================================
  function computeNodeSensitivity(bundle, hydRes, sourceNodeIdx) {
    var topo = _buildTopologyCache(bundle);
    var nodes = bundle.nodes;
    var nNodes = topo.nNodes;
    var rootIdx = topo.rootIdx;
    var children = topo.children;
    var parentEdge = topo.parentEdge;
    var tin = topo.tin;
    var tout = topo.tout;

    var k = parseInt(sourceNodeIdx, 10);
    if (!Number.isInteger(k) || k < 0 || k >= nNodes) {
      throw new Error("源节点索引越界：" + sourceNodeIdx);
    }

    var pathEdges = new Set();
    var pathNodes = new Set([k]);
    var cur = k;
    while (parentEdge[cur] !== null) {
      var pe = parentEdge[cur];
      pathEdges.add(pe[1]);
      pathNodes.add(pe[0]);
      cur = pe[0];
    }

    var qPerHh = Number(hydRes.summary.q_per_hh_ls);
    var isStatic = (hydRes.condition === "static");
    var nodeHyd = hydRes.node_hyd;
    var pipeHyd = hydRes.pipe_hyd;

    var sIn = new Float64Array(nNodes);
    var sOut = new Float64Array(nNodes);
    var blockedByPrv = new Uint8Array(nNodes);

    if (!isStatic) {
      if (nodeHyd[rootIdx].prv_clamped) {
        sOut[rootIdx] = 0.0;
      }
      var bfs = topo.bfsOrder;
      for (var bi = 0; bi < bfs.length; bi++) {
        var u = bfs[bi];
        var su = sOut[u];
        var uBlocked = blockedByPrv[u] === 1;
        var ch = children[u];
        for (var ci = 0; ci < ch.length; ci++) {
          var v = ch[ci][0];
          var pi = ch[ci][1];
          var dhwDq = 0.0;
          if (pathEdges.has(pi)) {
            var ph = pipeHyd[pi];
            if (ph.q_ls > 1e-15) {
              dhwDq = 1.852 * ph.hw / ph.q_ls;
            }
          }
          sIn[v] = su - dhwDq;
          if (nodeHyd[v].prv_clamped) {
            sOut[v] = 0.0;
            blockedByPrv[v] = (Math.abs(sIn[v]) > 1e-12 || uBlocked) ? 1 : 0;
          } else {
            sOut[v] = sIn[v];
            blockedByPrv[v] = uBlocked ? 1 : 0;
          }
        }
      }
    }

    var kTin = tin[k], kTout = tout[k];
    var nodeResults = Object.create(null);
    var affectedCount = 0;
    var minS = Infinity;
    for (var i = 0; i < nNodes; i++) {
      var valLs = sOut[i];
      if (valLs < minS) minS = valLs;
      var valHh = valLs * qPerHh;
      var isBlk = blockedByPrv[i] === 1;
      var rel;
      if (i === k) {
        rel = "self";
      } else if (kTin <= tin[i] && tin[i] <= kTout) {
        rel = isBlk ? "prv_isolated" : "downstream_direct";
      } else if (pathNodes.has(i)) {
        rel = "upstream_path";
      } else {
        rel = isBlk ? "prv_isolated" : (Math.abs(valLs) > 1e-12 ? "parallel_coupled" : "unaffected");
      }
      if (Math.abs(valLs) > 1e-9) affectedCount++;
      nodeResults[i] = {
        node_idx: i,
        node_number: nodes[i].node_number,
        dh_dq_m_per_ls: valLs,
        dh_dhh_m_per_hh: valHh,
        dh_in_dq_m_per_ls: sIn[i],
        relation: rel,
        blocked_by_prv: isBlk
      };
    }

    return {
      source_node_idx: k,
      source_node_number: nodes[k].node_number,
      condition: hydRes.condition,
      q_per_hh_ls: qPerHh,
      affected_node_count: affectedCount,
      min_dh_dq_m_per_ls: minS,
      min_dh_dhh_m_per_hh: minS * qPerHh,
      nodes: nodeResults
    };
  }

  function _extractChangeGroups(bundle, scenario, topo) {
    var nodes = bundle.nodes;
    var pipeByPi = topo.pipeByPi;
    var nnToIdx = topo.nnToIdx;
    var nNodes = topo.nNodes;
    var rootIdx = topo.rootIdx;
    var baseParams = bundle.params;
    var baseNodeHh = topo.baseNodeHh;

    var groups = [];

    // 1) 全局参数改动
    var gParams = scenario.global_params || {};
    var gpKeys = Object.keys(gParams);
    for (var gi = 0; gi < gpKeys.length; gi++) {
      var k = gpKeys[gi];
      var v = gParams[k];
      if (v === undefined || v === null) continue;
      var bv = baseParams[k];
      var changed = (typeof v === "number" && typeof bv === "number")
        ? (Math.abs(v - bv) > 1e-12)
        : (v !== bv);
      if (changed) {
        var lblZh = PARAM_LABELS_ZH[k] || k;
        var gpPatch = {};
        gpPatch[k] = v;
        groups.push({
          id: "global:" + k,
          kind: "global_param",
          label: "全局参数 " + lblZh + ": " + bv + " -> " + v,
          source_node_idx: rootIdx,
          source_node_number: nodes[rootIdx].node_number,
          patch: { global_params: gpPatch }
        });
      }
    }

    // 2) 管段改径与 SDR 手动改动
    var pOv = scenario.pipe_overrides || {};
    var pKeys = Object.keys(pOv);
    for (var pk = 0; pk < pKeys.length; pk++) {
      var ov = pOv[pKeys[pk]];
      if (!ov) continue;
      var pi = Number(pKeys[pk]);
      var p = pipeByPi[pi];
      var uNn = nodes[Number(p.u_dir)].node_number;
      var vIdx = Number(p.v_dir);
      var vNn = nodes[vIdx].node_number;
      if (ov.de !== undefined && ov.de !== null && parseInt(ov.de, 10) !== parseInt(p.de, 10)) {
        var newDe = parseInt(ov.de, 10);
        var pPatchDe = {};
        pPatchDe[pi] = { de: newDe };
        groups.push({
          id: "pipe_de:" + pi,
          kind: "pipe_de",
          label: "管段 " + uNn + "->" + vNn + " 改径 De" + p.de + "->De" + newDe,
          source_node_idx: vIdx,
          source_node_number: vNn,
          pipe_pi: pi,
          patch: { pipe_overrides: pPatchDe }
        });
      }
      var sdrM = ov.sdr_manual ? String(ov.sdr_manual).trim() : "";
      if (sdrM) {
        var pPatchSdr = {};
        pPatchSdr[pi] = { sdr_manual: sdrM };
        groups.push({
          id: "pipe_sdr:" + pi,
          kind: "pipe_sdr",
          label: "管段 " + uNn + "->" + vNn + " 指定 " + sdrM,
          source_node_idx: vIdx,
          source_node_number: vNn,
          pipe_pi: pi,
          patch: { pipe_overrides: pPatchSdr }
        });
      }
    }

    // 3) 节点级减压设施改动
    var prvs = scenario.node_prvs || {};
    var prvKeys = Object.keys(prvs);
    for (var vk = 0; vk < prvKeys.length; vk++) {
      var ni = _resolveNodeIdx(prvKeys[vk], nnToIdx, nNodes);
      var norm = _normalizePrvSpec(prvs[prvKeys[vk]]);
      if (norm.mode !== "none") {
        var nn = nodes[ni].node_number;
        var mlbl = PRV_MODE_LABELS_ZH[norm.mode];
        var prvPatch = {};
        prvPatch[ni] = norm;
        groups.push({
          id: "node_prv:" + ni,
          kind: "node_prv",
          label: "节点 " + nn + " " + mlbl + "(" + _fmtG(norm.value) + "m)",
          source_node_idx: ni,
          source_node_number: nn,
          patch: { node_prvs: prvPatch }
        });
      }
    }

    // 4) 节点户数改动
    var hhs = scenario.node_hh_overrides || {};
    var hhKeys = Object.keys(hhs);
    for (var hk = 0; hk < hhKeys.length; hk++) {
      var hNi = _resolveNodeIdx(hhKeys[hk], nnToIdx, nNodes);
      var oldV = baseNodeHh[hNi];
      var iv = parseInt(hhs[hhKeys[hk]], 10);
      if (iv !== oldV) {
        var hNn = nodes[hNi].node_number;
        var diff = iv - oldV;
        var signStr = diff >= 0 ? ("+" + diff) : String(diff);
        var hhPatch = {};
        hhPatch[hNi] = iv;
        groups.push({
          id: "node_hh:" + hNi,
          kind: "node_hh",
          label: "节点 " + hNn + " 户数 " + oldV + "->" + iv + " (" + signStr + "户)",
          source_node_idx: hNi,
          source_node_number: hNn,
          delta_hh: diff,
          patch: { node_hh_overrides: hhPatch }
        });
      }
    }

    return groups;
  }

  function _mergePatches(groups, indices) {
    var merged = {
      global_params: {},
      pipe_overrides: {},
      node_prvs: {},
      node_hh_overrides: {}
    };
    for (var i = 0; i < indices.length; i++) {
      var patch = groups[indices[i]].patch;
      if (patch.global_params) {
        Object.assign(merged.global_params, patch.global_params);
      }
      if (patch.pipe_overrides) {
        var pis = Object.keys(patch.pipe_overrides);
        for (var j = 0; j < pis.length; j++) {
          var pi = pis[j];
          if (!merged.pipe_overrides[pi]) merged.pipe_overrides[pi] = {};
          Object.assign(merged.pipe_overrides[pi], patch.pipe_overrides[pi]);
        }
      }
      if (patch.node_prvs) {
        Object.assign(merged.node_prvs, patch.node_prvs);
      }
      if (patch.node_hh_overrides) {
        Object.assign(merged.node_hh_overrides, patch.node_hh_overrides);
      }
    }
    return merged;
  }

  function _computeShapleyExact(bundle, groups, condition, mode, topo) {
    var gCnt = groups.length;
    var nNodes = topo.nNodes;
    var totalMasks = 1 << gCnt;
    var valCache = new Array(totalMasks);

    for (var mask = 0; mask < totalMasks; mask++) {
      var subIdxs = [];
      for (var g = 0; g < gCnt; g++) {
        if ((mask >> g) & 1) subIdxs.push(g);
      }
      var scenSub = subIdxs.length > 0 ? _mergePatches(groups, subIdxs) : null;
      var res = solveHydraulics(bundle, scenSub, condition, mode);
      var arr = new Float64Array(nNodes);
      for (var ni = 0; ni < nNodes; ni++) {
        arr[ni] = res.node_hyd[ni].fh;
      }
      valCache[mask] = arr;
    }

    var fact = new Array(gCnt + 1);
    fact[0] = 1;
    for (var f = 1; f <= gCnt; f++) fact[f] = fact[f - 1] * f;
    var denom = fact[gCnt];

    var phi = new Array(gCnt);
    for (var g0 = 0; g0 < gCnt; g0++) phi[g0] = new Float64Array(nNodes);

    for (var gIdx = 0; gIdx < gCnt; gIdx++) {
      var bit = 1 << gIdx;
      var phiG = phi[gIdx];
      for (var m = 0; m < totalMasks; m++) {
        if (m & bit) continue;
        var sSize = _popcount(m);
        var weight = (fact[sSize] * fact[gCnt - sSize - 1]) / denom;
        var vWithout = valCache[m];
        var vWith = valCache[m | bit];
        for (var i = 0; i < nNodes; i++) {
          var diff = vWith[i] - vWithout[i];
          if (diff !== 0.0) {
            phiG[i] += weight * diff;
          }
        }
      }
    }
    return phi;
  }

  function _computeEdgeAumannShapley(bundle, groups, baseRes, currRes, condition, topo) {
    var gCnt = groups.length;
    var nNodes = topo.nNodes;
    var rootIdx = topo.rootIdx;
    var children = topo.children;
    var tin = topo.tin;
    var tout = topo.tout;

    var phi = new Array(gCnt);
    for (var g0 = 0; g0 < gCnt; g0++) phi[g0] = new Float64Array(nNodes);

    var gidToIdx = Object.create(null);
    var hhGroups = [];
    var prvGroupByNode = Object.create(null);
    var deGroupByPi = Object.create(null);
    var sdrGroupByPi = Object.create(null);
    var qGlobalGroups = [];
    var qGlobalSet = {
      "global:population": true,
      "global:quota_l_cap_d": true,
      "global:leak_rate": true,
      "global:unforeseen_rate": true,
      "global:kh": true
    };

    for (var idx = 0; idx < gCnt; idx++) {
      var grp = groups[idx];
      gidToIdx[grp.id] = idx;
      if (grp.kind === "node_hh") hhGroups.push(idx);
      else if (grp.kind === "node_prv") prvGroupByNode[grp.source_node_idx] = idx;
      else if (grp.kind === "pipe_de") deGroupByPi[grp.pipe_pi] = idx;
      else if (grp.kind === "pipe_sdr") sdrGroupByPi[grp.pipe_pi] = idx;
      if (qGlobalSet[grp.id]) qGlobalGroups.push(idx);
    }

    var startHglG = gidToIdx["global:start_hgl_m"];
    var coverG = gidToIdx["global:cover_m"];
    var chG = gidToIdx["global:ch"];
    var localG = gidToIdx["global:local_coeff"];

    var hglAttr = new Array(nNodes);
    for (var ni = 0; ni < nNodes; ni++) hglAttr[ni] = new Float64Array(gCnt);

    var dStartHgl = currRes.node_hyd[rootIdx].hgl_in - baseRes.node_hyd[rootIdx].hgl_in;
    if (Math.abs(dStartHgl) > 1e-15 && startHglG !== undefined) {
      hglAttr[rootIdx][startHglG] += dStartHgl;
    }

    var rDropDiff = currRes.node_hyd[rootIdx].effective_drop - baseRes.node_hyd[rootIdx].effective_drop;
    if (Math.abs(rDropDiff) > 1e-15 && prvGroupByNode[rootIdx] !== undefined) {
      hglAttr[rootIdx][prvGroupByNode[rootIdx]] -= rDropDiff;
    }

    var baseQPerHh = Number(baseRes.summary.q_per_hh_ls);
    var currQPerHh = Number(currRes.summary.q_per_hh_ls);
    var quadTs = [0.1, 0.3, 0.5, 0.7, 0.9];
    var quadW = 1.0 / quadTs.length;
    var bfs = topo.bfsOrder;

    for (var bi = 0; bi < bfs.length; bi++) {
      var u = bfs[bi];
      var chU = children[u];
      for (var ci = 0; ci < chU.length; ci++) {
        var v = chU[ci][0];
        var pi = chU[ci][1];
        var cl = chU[ci][2];
        var vec = new Float64Array(hglAttr[u]);
        var ph0 = baseRes.pipe_hyd[pi];
        var ph1 = currRes.pipe_hyd[pi];
        var dHw = ph1.hw - ph0.hw;

        if (condition === "dynamic" && Math.abs(dHw) > 1e-15) {
          var q0 = ph0.q_ls, q1 = ph1.q_ls;
          var k0 = q0 > 1e-15 ? (ph0.hw / Math.pow(q0, 1.852)) : 0.0;
          var k1 = q1 > 1e-15 ? (ph1.hw / Math.pow(q1, 1.852)) : 0.0;
          if (q0 <= 1e-15) {
            var ch0 = Number(baseRes.params.ch);
            var lc0 = Number(baseRes.params.local_coeff);
            var di0 = ph0.di_mm / 1000.0;
            k0 = (1.0 + lc0) * 10.67 * cl / (Math.pow(ch0, 1.852) * Math.pow(di0, 4.87) * Math.pow(1000.0, 1.852));
          }
          if (q1 <= 1e-15) {
            var ch1 = Number(currRes.params.ch);
            var lc1 = Number(currRes.params.local_coeff);
            var di1 = ph1.di_mm / 1000.0;
            k1 = (1.0 + lc1) * 10.67 * cl / (Math.pow(ch1, 1.852) * Math.pow(di1, 4.87) * Math.pow(1000.0, 1.852));
          }

          var dq = q1 - q0;
          var dk = k1 - k0;

          var dHwK = 0.0, dHwQ = 0.0;
          for (var qi = 0; qi < quadTs.length; qi++) {
            var t = quadTs[qi];
            var kt = k0 + t * dk;
            var qt = Math.max(0.0, q0 + t * dq);
            dHwK += quadW * dk * Math.pow(qt, 1.852);
            if (qt > 1e-15) {
              dHwQ += quadW * kt * 1.852 * Math.pow(qt, 0.852) * dq;
            }
          }
          var rem = dHw - (dHwK + dHwQ);
          if (Math.abs(dHwK) + Math.abs(dHwQ) > 1e-15) {
            var absK = Math.abs(dHwK), absQ = Math.abs(dHwQ);
            dHwK += rem * (absK / (absK + absQ));
            dHwQ += rem * (absQ / (absK + absQ));
          } else {
            dHwK += rem;
          }

          // 1) 阻力项 d_hw_k
          if (Math.abs(dHwK) > 1e-15) {
            var resTerms = [];
            if (deGroupByPi[pi] !== undefined && Math.abs(ph1.di_mm - ph0.di_mm) > 1e-12) {
              resTerms.push([deGroupByPi[pi], -4.87 * Math.log(ph1.di_mm / ph0.di_mm)]);
            } else if (sdrGroupByPi[pi] !== undefined && Math.abs(ph1.di_mm - ph0.di_mm) > 1e-12) {
              resTerms.push([sdrGroupByPi[pi], -4.87 * Math.log(ph1.di_mm / ph0.di_mm)]);
            }
            if (chG !== undefined) {
              var c0 = Number(baseRes.params.ch), c1 = Number(currRes.params.ch);
              if (Math.abs(c1 - c0) > 1e-12) resTerms.push([chG, -1.852 * Math.log(c1 / c0)]);
            }
            if (localG !== undefined) {
              var l0 = Number(baseRes.params.local_coeff), l1 = Number(currRes.params.local_coeff);
              if (Math.abs(l1 - l0) > 1e-12) resTerms.push([localG, Math.log((1.0 + l1) / (1.0 + l0))]);
            }
            if (resTerms.length > 0) {
              var denomW = 0.0;
              for (var rti = 0; rti < resTerms.length; rti++) denomW += resTerms[rti][1];
              if (Math.abs(denomW) > 1e-12) {
                for (var r2 = 0; r2 < resTerms.length; r2++) {
                  vec[resTerms[r2][0]] -= dHwK * (resTerms[r2][1] / denomW);
                }
              } else {
                for (var r3 = 0; r3 < resTerms.length; r3++) {
                  vec[resTerms[r3][0]] -= dHwK / resTerms.length;
                }
              }
            } else if (deGroupByPi[pi] !== undefined) {
              vec[deGroupByPi[pi]] -= dHwK;
            } else if (sdrGroupByPi[pi] !== undefined) {
              vec[sdrGroupByPi[pi]] -= dHwK;
            } else {
              vec[0] -= dHwK;
            }
          }

          // 2) 流量项 d_hw_q（防 ΔQ == 0 除零）
          if (Math.abs(dHwQ) > 1e-15 && Math.abs(dq) > 1e-12) {
            var vTin = tin[v], vTout = tout[v];
            var qTerms = [];
            var subHh0 = baseRes.node_hyd[v].sub_hh;
            var subHh1 = currRes.node_hyd[v].sub_hh;
            var dqGlobal = 0.5 * (subHh0 + subHh1) * (currQPerHh - baseQPerHh);
            if (Math.abs(dqGlobal) > 1e-15 && qGlobalGroups.length > 0) {
              var perG = dqGlobal / qGlobalGroups.length;
              for (var qgi = 0; qgi < qGlobalGroups.length; qgi++) {
                qTerms.push([qGlobalGroups[qgi], perG]);
              }
            }
            var avgQhh = 0.5 * (baseQPerHh + currQPerHh);
            for (var hgi = 0; hgi < hhGroups.length; hgi++) {
              var hgIdx = hhGroups[hgi];
              var srcN = groups[hgIdx].source_node_idx;
              if (vTin <= tin[srcN] && tin[srcN] <= vTout) {
                qTerms.push([hgIdx, groups[hgIdx].delta_hh * avgQhh]);
              }
            }
            var sumDq = 0.0;
            for (var qti = 0; qti < qTerms.length; qti++) sumDq += qTerms[qti][1];
            if (Math.abs(sumDq) > 1e-12) {
              for (var qt2 = 0; qt2 < qTerms.length; qt2++) {
                vec[qTerms[qt2][0]] -= dHwQ * (qTerms[qt2][1] / sumDq);
              }
            }
          }
        }

        // 3) 节点 v PRV
        var nhV0 = baseRes.node_hyd[v];
        var nhV1 = currRes.node_hyd[v];
        if (nhV1.prv_clamped) {
          var actualDhgl = nhV1.hgl - nhV0.hgl;
          vec = new Float64Array(gCnt);
          if (prvGroupByNode[v] !== undefined) {
            vec[prvGroupByNode[v]] = actualDhgl;
          } else {
            vec[0] = actualDhgl;
          }
        } else {
          var dDrop = nhV1.effective_drop - nhV0.effective_drop;
          if (Math.abs(dDrop) > 1e-15 && prvGroupByNode[v] !== undefined) {
            vec[prvGroupByNode[v]] -= dDrop;
          }
        }
        hglAttr[v] = vec;
      }
    }

    // HGL -> 自由水头 fh
    for (var iN = 0; iN < nNodes; iN++) {
      var dPe = currRes.node_hyd[iN].pipe_elev - baseRes.node_hyd[iN].pipe_elev;
      var vOut = new Float64Array(hglAttr[iN]);
      if (Math.abs(dPe) > 1e-15) {
        var dCover = -(Number(currRes.params.cover_m) - Number(baseRes.params.cover_m));
        if (Math.abs(dCover) > 1e-15 && coverG !== undefined) {
          vOut[coverG] -= dCover;
        }
        var dPeDe = dPe - dCover;
        if (Math.abs(dPeDe) > 1e-15) {
          var inPi = topo.nodeToInPipe[iN];
          if (inPi === null && topo.children[rootIdx].length > 0) {
            inPi = topo.children[rootIdx][0][1];
          }
          if (inPi !== null && deGroupByPi[inPi] !== undefined) {
            vOut[deGroupByPi[inPi]] -= dPeDe;
          }
        }
      }
      var targetDfh = currRes.node_hyd[iN].fh - baseRes.node_hyd[iN].fh;
      var curSum = 0.0;
      for (var g1 = 0; g1 < gCnt; g1++) curSum += vOut[g1];
      var err = targetDfh - curSum;
      if (Math.abs(err) > 1e-10 && gCnt > 0) {
        var absSum = 0.0;
        for (var g2 = 0; g2 < gCnt; g2++) absSum += Math.abs(vOut[g2]);
        if (absSum > 1e-12) {
          for (var g3 = 0; g3 < gCnt; g3++) vOut[g3] += err * (Math.abs(vOut[g3]) / absSum);
        } else {
          vOut[0] += err;
        }
      }
      for (var g4 = 0; g4 < gCnt; g4++) {
        phi[g4][iN] = vOut[g4];
      }
    }
    return phi;
  }

  function computeAttribution(bundle, scenario, condition, mode) {
    var cond = condition || "dynamic";
    var md = mode || "check";
    var scen = scenario || {};
    var topo = _buildTopologyCache(bundle);
    var nodes = bundle.nodes;
    var nNodes = topo.nNodes;
    var orderedPis = topo.orderedPis;
    var pipeByPi = topo.pipeByPi;
    var tin = topo.tin;
    var tout = topo.tout;

    var baseRes = solveHydraulics(bundle, null, cond, md);
    var currRes = solveHydraulics(bundle, scen, cond, md);

    var groups = _extractChangeGroups(bundle, scen, topo);
    var gCnt = groups.length;

    var method, phi;
    if (gCnt === 0) {
      method = "none";
      phi = [];
    } else if (gCnt <= 8) {
      method = "exact_shapley";
      phi = _computeShapleyExact(bundle, groups, cond, md, topo);
    } else {
      method = "edge_aumann_shapley";
      phi = _computeEdgeAumannShapley(bundle, groups, baseRes, currRes, cond, topo);
    }

    function impactType(gIdx, nodeI) {
      var g = groups[gIdx];
      if (g.kind === "global_param") return "direct";
      var src = g.source_node_idx;
      var inSub = (tin[src] <= tin[nodeI] && tin[nodeI] <= tout[src]);
      return inSub ? "direct" : "indirect";
    }

    var nodeAttribution = Object.create(null);
    var maxEfficiencyErr = 0.0;

    for (var i = 0; i < nNodes; i++) {
      var fh0 = baseRes.node_hyd[i].fh;
      var fh1 = currRes.node_hyd[i].fh;
      var dfh = fh1 - fh0;
      var contribs = [];
      var directSum = 0.0;
      var indirectSum = 0.0;
      for (var gIdx = 0; gIdx < gCnt; gIdx++) {
        var val = phi[gIdx][i];
        if (Math.abs(val) > 1e-9) {
          var itype = impactType(gIdx, i);
          if (itype === "direct") directSum += val;
          else indirectSum += val;
          contribs.push({
            group_id: groups[gIdx].id,
            label: groups[gIdx].label,
            kind: groups[gIdx].kind,
            source_node_idx: groups[gIdx].source_node_idx,
            source_node_number: groups[gIdx].source_node_number,
            delta_fh: val,
            impact_type: itype
          });
        }
      }
      contribs.sort(function (a, b) { return Math.abs(b.delta_fh) - Math.abs(a.delta_fh); });
      var sumC = 0.0;
      for (var ci = 0; ci < contribs.length; ci++) sumC += contribs[ci].delta_fh;
      var effErr = gCnt > 0 ? Math.abs(sumC - dfh) : Math.abs(dfh);
      if (effErr > maxEfficiencyErr) maxEfficiencyErr = effErr;
      var dom = contribs.length > 0 ? contribs[0] : null;
      nodeAttribution[i] = {
        node_idx: i,
        node_number: nodes[i].node_number,
        fh_base: fh0,
        fh_curr: fh1,
        delta_fh: dfh,
        direct_delta_fh: directSum,
        indirect_delta_fh: indirectSum,
        dominant_group_id: dom ? dom.group_id : null,
        dominant_group_label: dom ? dom.label : null,
        dominant_source_node_idx: dom ? dom.source_node_idx : null,
        dominant_source_node_number: dom ? dom.source_node_number : null,
        dominant_impact_type: dom ? dom.impact_type : "none",
        contributions: contribs
      };
    }

    // 离散状态翻转
    var fhMin = currRes.params.fh_min !== undefined ? Number(currRes.params.fh_min) : 16.0;
    var fhMax = currRes.params.fh_max !== undefined ? Number(currRes.params.fh_max) : 40.0;
    var pThresh = Number(currRes.params.pressure_threshold_m || 70.0);

    var sdrFlips = [];
    for (var piIdx = 0; piIdx < orderedPis.length; piIdx++) {
      var pi = orderedPis[piIdx];
      var s0 = baseRes.pipe_hyd[pi].sdr;
      var s1 = currRes.pipe_hyd[pi].sdr;
      if (s0 !== s1) {
        var p = pipeByPi[pi];
        sdrFlips.push({
          pi: pi,
          u_node: nodes[Number(p.u_dir)].node_number,
          v_node: nodes[Number(p.v_dir)].node_number,
          from_sdr: s0,
          to_sdr: s1
        });
      }
    }

    var prvFlips = [];
    var pressureFlips = [];
    for (var nI = 0; nI < nNodes; nI++) {
      var nh0 = baseRes.node_hyd[nI];
      var nh1 = currRes.node_hyd[nI];
      if (nh0.prv_status !== nh1.prv_status) {
        prvFlips.push({
          node_idx: nI,
          node_number: nodes[nI].node_number,
          from_status: nh0.prv_status,
          to_status: nh1.prv_status,
          effective_drop: nh1.effective_drop
        });
      }
      var f0 = nh0.fh, f1 = nh1.fh;
      var flipsI = [];
      if (f0 >= 0.0 && f1 < 0.0) flipsI.push("新增负压(<0m)");
      else if (f0 < 0.0 && f1 >= 0.0) flipsI.push("消除负压(<0m)");
      if (f0 >= fhMin && f1 < fhMin) flipsI.push("新增欠压(<" + _fmtG(fhMin) + "m)");
      else if (f0 < fhMin && f1 >= fhMin) flipsI.push("消除欠压(<" + _fmtG(fhMin) + "m)");
      if (f0 <= pThresh && f1 > pThresh) flipsI.push("新增超压(>" + _fmtG(pThresh) + "m)");
      else if (f0 > pThresh && f1 <= pThresh) flipsI.push("消除超压(>" + _fmtG(pThresh) + "m)");
      if (nh1.is_leaf) {
        if (f0 <= fhMax && f1 > fhMax) flipsI.push("末端新增偏高(>" + _fmtG(fhMax) + "m)");
        else if (f0 > fhMax && f1 <= fhMax) flipsI.push("末端消除偏高(>" + _fmtG(fhMax) + "m)");
      }
      if (flipsI.length > 0) {
        pressureFlips.push({
          node_idx: nI,
          node_number: nodes[nI].node_number,
          hh: nh1.hh,
          fh_base: f0,
          fh_curr: f1,
          delta_fh: f1 - f0,
          flips: flipsI
        });
      }
    }

    // 三层片区影响统计
    var zones = computeZones(bundle, scen, currRes);

    function summarizeZoneList(zList) {
      var out = [];
      for (var zi = 0; zi < zList.length; zi++) {
        var z = zList[zi];
        var nidxs = z.node_idxs;
        var totHh = 0, affNodes = 0, affHh = 0;
        var upAddHh = 0, upResHh = 0, opAddHh = 0, opResHh = 0, negAddHh = 0, negResHh = 0;
        var maxDfh = -Infinity, minDfh = Infinity, maxAbsDfh = 0.0, sumDfh = 0.0;
        var groupScore = Object.create(null);
        var groupMeta = Object.create(null);
        var groupTypes = Object.create(null);

        for (var j = 0; j < nidxs.length; j++) {
          var idxN = nidxs[j];
          var bNh = baseRes.node_hyd[idxN];
          var cNh = currRes.node_hyd[idxN];
          var hhI = cNh.hh;
          totHh += hhI;
          var bf = bNh.fh, cf = cNh.fh;
          var d = cf - bf;
          if (d > maxDfh) maxDfh = d;
          if (d < minDfh) minDfh = d;
          if (Math.abs(d) > maxAbsDfh) maxAbsDfh = Math.abs(d);
          sumDfh += d;

          var flipped = ((bf < fhMin) !== (cf < fhMin)) ||
                        ((bf > pThresh) !== (cf > pThresh)) ||
                        ((bf < 0.0) !== (cf < 0.0));
          if (Math.abs(d) > 0.01 || flipped) {
            affNodes++;
            affHh += hhI;
          }
          if (bf >= fhMin && cf < fhMin) upAddHh += hhI;
          else if (bf < fhMin && cf >= fhMin) upResHh += hhI;
          if (bf <= pThresh && cf > pThresh) opAddHh += hhI;
          else if (bf > pThresh && cf <= pThresh) opResHh += hhI;
          if (bf >= 0.0 && cf < 0.0) negAddHh += hhI;
          else if (bf < 0.0 && cf >= 0.0) negResHh += hhI;

          var wNode = Math.max(1, hhI);
          var cList = nodeAttribution[idxN].contributions;
          for (var cI = 0; cI < cList.length; cI++) {
            var cObj = cList[cI];
            var gid = cObj.group_id;
            groupScore[gid] = (groupScore[gid] || 0.0) + Math.abs(cObj.delta_fh) * wNode;
            groupMeta[gid] = cObj;
            if (!groupTypes[gid]) groupTypes[gid] = new Set();
            groupTypes[gid].add(cObj.impact_type);
          }
        }

        var domGid = null, bestSc = -1;
        var gScoreKeys = Object.keys(groupScore);
        for (var sk = 0; sk < gScoreKeys.length; sk++) {
          var gk = gScoreKeys[sk];
          if (groupScore[gk] > bestSc) {
            bestSc = groupScore[gk];
            domGid = gk;
          }
        }
        var domMeta = domGid ? groupMeta[domGid] : null;
        var domTypeSet = domGid ? groupTypes[domGid] : null;
        var domItype = "none";
        if (domTypeSet && domTypeSet.size === 1) {
          domItype = Array.from(domTypeSet)[0];
        } else if (domTypeSet && domTypeSet.size > 1) {
          domItype = "mixed";
        }

        out.push({
          zone_id: z.zone_id,
          zone_name: z.name,
          layer: z.layer,
          node_count: nidxs.length,
          total_hh: totHh,
          affected_node_count: affNodes,
          affected_hh: affHh,
          max_delta_fh: nidxs.length ? maxDfh : 0.0,
          min_delta_fh: nidxs.length ? minDfh : 0.0,
          max_abs_delta_fh: maxAbsDfh,
          avg_delta_fh: nidxs.length ? (sumDfh / nidxs.length) : 0.0,
          underpressure_added_hh: upAddHh,
          underpressure_resolved_hh: upResHh,
          overpressure_added_hh: opAddHh,
          overpressure_resolved_hh: opResHh,
          negative_added_hh: negAddHh,
          negative_resolved_hh: negResHh,
          dominant_group_id: domGid,
          dominant_group_label: domMeta ? domMeta.label : null,
          dominant_source_node_idx: domMeta ? domMeta.source_node_idx : null,
          dominant_source_node_number: domMeta ? domMeta.source_node_number : null,
          dominant_impact_type: domItype
        });
      }
      return out;
    }

    var cleanGroups = groups.map(function (g) {
      var copy = Object.assign({}, g);
      delete copy.patch;
      return copy;
    });

    return {
      method: method,
      condition: cond,
      mode: md,
      group_count: gCnt,
      max_efficiency_err: maxEfficiencyErr,
      change_groups: cleanGroups,
      base_summary: baseRes.summary,
      curr_summary: currRes.summary,
      node_attribution: nodeAttribution,
      state_flips: {
        sdr_flips: sdrFlips,
        prv_flips: prvFlips,
        pressure_flips: pressureFlips
      },
      zone_impact: {
        topo_branches: summarizeZoneList(zones.topo_branches),
        pressure_zones: summarizeZoneList(zones.pressure_zones),
        custom_zones: summarizeZoneList(zones.custom_zones)
      }
    };
  }

  // =========================================================================
  // 6. 路径纵断面与沿程水损瓶颈分析
  // =========================================================================
  function computePathProfile(bundle, hydDyn, hydSta, targetNodeIdx) {
    var topo = _buildTopologyCache(bundle);
    var nodes = bundle.nodes;
    var nNodes = topo.nNodes;
    var rootIdx = topo.rootIdx;
    var parentEdge = topo.parentEdge;
    var pipeByPi = topo.pipeByPi;

    var tgt = parseInt(targetNodeIdx, 10);
    if (!Number.isInteger(tgt) || tgt < 0 || tgt >= nNodes) {
      throw new Error("目标节点索引越界：" + targetNodeIdx);
    }

    var nodeChain = [];
    var edgeChain = [];
    var cur = tgt;
    while (true) {
      nodeChain.push(cur);
      var pe = parentEdge[cur];
      if (pe === null) break;
      edgeChain.push([pe[0], cur, pe[1], pe[2]]);
      cur = pe[0];
    }
    nodeChain.reverse();
    edgeChain.reverse();

    // 隐患索引
    var hazardsByPi = Object.create(null);
    var audit = bundle.terrain && bundle.terrain.spatial_audit;
    if (audit) {
      var allHz = (audit.crests || []).concat(audit.troughs || []);
      for (var hi = 0; hi < allHz.length; hi++) {
        var hPi = Number(allHz[hi].pi);
        if (!hazardsByPi[hPi]) hazardsByPi[hPi] = [];
        hazardsByPi[hPi].push(allHz[hi]);
      }
    }

    var coverM = Number(hydDyn.params.cover_m);
    var points = [];
    var pathHazards = [];

    function makeNodePoint(sta, ni, pipePi, lineName, de, sdrDyn, side) {
      var nd = nodes[ni];
      var ndDyn = hydDyn.node_hyd[ni];
      var ndSta = hydSta.node_hyd[ni];
      var hglD = side === "in" ? ndDyn.hgl_in : ndDyn.hgl;
      var fhD = side === "in" ? ndDyn.fh_in : ndDyn.fh;
      var hglS = side === "in" ? ndSta.hgl_in : ndSta.hgl;
      var fhS = side === "in" ? ndSta.fh_in : ndSta.fh;
      var peElev = ndDyn.pipe_elev;
      return {
        station_m: _roundN(sta, 4),
        is_node: true,
        prv_side: side,
        node_idx: ni,
        node_number: nd.node_number,
        well_type: nd.well_type,
        pipe_pi: pipePi,
        line_name: lineName,
        ground_elev: ndDyn.ground_elev,
        pipe_center_elev: peElev,
        pipe_invert_elev: peElev - de / 2000.0,
        hgl_dyn: hglD,
        fh_dyn: fhD,
        hgl_sta: hglS,
        fh_sta: fhS,
        de: de,
        sdr_dyn: sdrDyn,
        prv_mode: ndDyn.prv_mode,
        prv_status_dyn: ndDyn.prv_status,
        prv_status_sta: ndSta.prv_status,
        effective_drop_dyn: ndDyn.effective_drop,
        effective_drop_sta: ndSta.effective_drop,
        interp_fallback: false,
        hazard_flags: []
      };
    }

    var firstDe = edgeChain.length > 0
      ? hydDyn.pipe_hyd[edgeChain[0][2]].de
      : parseInt(hydDyn.params.root_out_de || 125, 10);
    var firstSdr = edgeChain.length > 0 ? hydDyn.pipe_hyd[edgeChain[0][2]].sdr : "-";
    if (hydDyn.node_hyd[rootIdx].prv_mode !== "none") {
      points.push(makeNodePoint(0.0, rootIdx, null, "主管", firstDe, firstSdr, "in"));
    }
    points.push(makeNodePoint(0.0, rootIdx, null, "主管", firstDe, firstSdr, "out"));

    var cumSta = 0.0;
    var totalHwDyn = 0.0;
    var segRecords = [];

    for (var ei = 0; ei < edgeChain.length; ei++) {
      var u = edgeChain[ei][0];
      var v = edgeChain[ei][1];
      var pi = edgeChain[ei][2];
      var cl = edgeChain[ei][3];
      var phD = hydDyn.pipe_hyd[pi];
      var phS = hydSta.pipe_hyd[pi];
      var pMeta = pipeByPi[pi];
      var lineName = String(pMeta.line_name || "主管");
      var de = phD.de;
      var sdrD = phD.sdr;
      totalHwDyn += phD.hw;

      var segHz = hazardsByPi[pi];
      if (segHz) {
        for (var hzi = 0; hzi < segHz.length; hzi++) {
          var hzCopy = Object.assign({}, segHz[hzi]);
          hzCopy.path_station_m = _roundN(cumSta + Number(segHz[hzi].rel_frac || 0.5) * cl, 2);
          pathHazards.push(hzCopy);
        }
      }

      var samples = pMeta.profile_samples;
      if (samples && samples.length > 2) {
        for (var si = 1; si < samples.length - 1; si++) {
          var s = samples[si];
          var frac = Number(s.frac);
          var st = cumSta + frac * cl;
          var gz = Number(s.ground_z);
          var pz = gz - coverM - de / 2000.0;
          var hglD = phD.hgl_u - frac * phD.hw;
          var hglS = phS.hgl_u;
          var hflags = [];
          if (s.is_crest) hflags.push("局部凸峰(气囊/负压风险)");
          if (s.is_trough) hflags.push("局部深谷(隐蔽超压风险)");
          points.push({
            station_m: _roundN(st, 4),
            is_node: false,
            prv_side: null,
            node_idx: null,
            node_number: null,
            well_type: null,
            pipe_pi: pi,
            line_name: lineName,
            ground_elev: gz,
            pipe_center_elev: pz,
            pipe_invert_elev: pz - de / 2000.0,
            hgl_dyn: hglD,
            fh_dyn: hglD - pz,
            hgl_sta: hglS,
            fh_sta: hglS - pz,
            de: de,
            sdr_dyn: sdrD,
            prv_mode: "none",
            prv_status_dyn: null,
            prv_status_sta: null,
            effective_drop_dyn: 0.0,
            effective_drop_sta: 0.0,
            interp_fallback: Boolean(s.interp_fallback),
            hazard_flags: hflags
          });
        }
      }

      cumSta += cl;
      if (hydDyn.node_hyd[v].prv_mode !== "none" || hydSta.node_hyd[v].prv_mode !== "none") {
        points.push(makeNodePoint(cumSta, v, pi, lineName, de, sdrD, "in"));
      }
      points.push(makeNodePoint(cumSta, v, pi, lineName, de, sdrD, "out"));

      var unitHw = cl > 0.1 ? (phD.hw / cl) : 0.0;
      segRecords.push({
        pi: pi,
        u_idx: u,
        v_idx: v,
        u_node: nodes[u].node_number,
        v_node: nodes[v].node_number,
        line_name: lineName,
        start_station_m: _roundN(cumSta - cl, 2),
        end_station_m: _roundN(cumSta, 2),
        center_len: cl,
        de: de,
        sdr: sdrD,
        q_ls: phD.q_ls,
        vel: phD.vel,
        hf: phD.hf,
        hj: phD.hj,
        hw: phD.hw,
        unit_hw_m_per_m: unitHw,
        slope_m_per_km: unitHw * 1000.0
      });
    }

    for (var srI = 0; srI < segRecords.length; srI++) {
      segRecords[srI].hw_share_pct = totalHwDyn > 1e-12 ? (segRecords[srI].hw / totalHwDyn * 100.0) : 0.0;
    }

    var bottleneckPipes = segRecords
      .filter(function (sr) { return sr.center_len > 0.1; })
      .sort(function (a, b) {
        if (b.unit_hw_m_per_m !== a.unit_hw_m_per_m) return b.unit_hw_m_per_m - a.unit_hw_m_per_m;
        if (b.hw !== a.hw) return b.hw - a.hw;
        return a.pi - b.pi;
      })
      .slice(0, 5);
    var minPathFhDyn = Infinity, maxPathFhSta = -Infinity;
    for (var piP = 0; piP < points.length; piP++) {
      if (points[piP].fh_dyn < minPathFhDyn) minPathFhDyn = points[piP].fh_dyn;
      if (points[piP].fh_sta > maxPathFhSta) maxPathFhSta = points[piP].fh_sta;
    }

    return {
      root_idx: rootIdx,
      root_node_number: nodes[rootIdx].node_number,
      target_node_idx: tgt,
      target_node_number: nodes[tgt].node_number,
      total_length_m: cumSta,
      segment_count: edgeChain.length,
      total_hw_dyn_m: totalHwDyn,
      target_fh_dyn_m: hydDyn.node_hyd[tgt].fh,
      target_fh_sta_m: hydSta.node_hyd[tgt].fh,
      min_path_fh_dyn_m: minPathFhDyn,
      max_path_fh_sta_m: maxPathFhSta,
      points: points,
      bottleneck_pipes: bottleneckPipes,
      hazards: pathHazards
    };
  }

  // =========================================================================
  // 7. 水锤初筛与 MOC 标准输入包构建
  // =========================================================================
  function computeWaveSpeed(diMm, wallMm, whParams) {
    var p = Object.assign({}, DEFAULT_WH_PARAMS, whParams || {});
    var kwPa = Number(p.kw_gpa) * 1e9;
    var epPa = Number(p.ep_mpa) * 1e6;
    var rho = Number(p.rho);
    var psi = Number(p.psi);
    if (diMm <= 0.0 || wallMm <= 0.0) {
      throw new Error("管段内径(" + diMm + "mm)和壁厚(" + wallMm + "mm)必须为正数。");
    }
    var cWater = Math.sqrt(kwPa / rho);
    var denom = Math.sqrt(1.0 + (kwPa / epPa) * (diMm / wallMm) * psi);
    return cWater / denom;
  }

  function _resolveScopePipes(bundle, scope, selectedPipes, targetNodeIdx) {
    var topo = _buildTopologyCache(bundle);
    var orderedPis = topo.orderedPis;
    var validSet = new Set(orderedPis);
    var sc = scope || "whole_network";

    if (sc === "whole_network") {
      return orderedPis.slice();
    }
    if (sc === "selected_pipes") {
      if (!selectedPipes || !selectedPipes.length) {
        return [];
      }
      var out = [];
      var seen = new Set();
      for (var i = 0; i < selectedPipes.length; i++) {
        var pi = Number(selectedPipes[i]);
        if (!validSet.has(pi)) throw new Error("无效管段索引 pi=" + pi);
        if (!seen.has(pi)) {
          seen.add(pi);
          out.push(pi);
        }
      }
      return out;
    }
    if (sc === "path_to_node") {
      if (targetNodeIdx === null || targetNodeIdx === undefined) {
        throw new Error("scope='path_to_node' 时必须提供 targetNodeIdx。");
      }
      var tgt = parseInt(targetNodeIdx, 10);
      if (tgt < 0 || tgt >= topo.nNodes) throw new Error("目标节点索引越界：" + tgt);
      var chain = [];
      var cur = tgt;
      while (topo.parentEdge[cur] !== null) {
        var pe = topo.parentEdge[cur];
        chain.push(pe[1]);
        cur = pe[0];
      }
      chain.reverse();
      return chain;
    }
    throw new Error("不支持的 scope='" + sc + "'，应为 whole_network / selected_pipes / path_to_node");
  }

  function computeWaterHammerScreening(bundle, hydDyn, scope, selectedPipes, targetNodeIdx, whParams) {
    var p = Object.assign({}, DEFAULT_WH_PARAMS, whParams || {});
    var g = Number(p.g);
    var cavThresh = Number(p.cavitation_head_m);
    var pnWarnRatio = Number(p.pn_warn_ratio);
    var midSurgeM = Number(p.mid_surge_m);

    var sc = scope || "whole_network";
    var targetPis = _resolveScopePipes(bundle, sc, selectedPipes, targetNodeIdx);
    var topo = _buildTopologyCache(bundle);
    var nodes = bundle.nodes;
    var pipeByPi = topo.pipeByPi;
    var pipeHyd = hydDyn.pipe_hyd;

    var records = [];
    var highCnt = 0, midCnt = 0, lowCnt = 0;
    var exceedPnCnt = 0, cavCnt = 0;
    var minA = Infinity, maxA = -Infinity;
    var maxSurge = 0.0, maxHmax = -Infinity, minHmin = Infinity;
    var sumPhaseS = 0.0;

    for (var i = 0; i < targetPis.length; i++) {
      var pi = targetPis[i];
      var pm = pipeByPi[pi];
      var ph = pipeHyd[pi];
      var u = Number(pm.u_dir);
      var v = Number(pm.v_dir);
      var cl = Number(ph.center_len);
      var diMm = Number(ph.di_mm);
      var wallMm = Number(ph.wall);
      var vel = Number(ph.vel);
      var sdr = String(ph.sdr);
      var pnMpa = Number(SDR_PN_MPA[sdr]);
      var pnHeadM = pnMpa * 100.0;

      var a = computeWaveSpeed(diMm, wallMm, p);
      var tPhase = a > 1e-9 ? (2.0 * cl / a) : 0.0;
      var deltaHj = a * vel / g;

      var fhSteadyMax = Math.max(Number(ph.fh_u), Number(ph.fh_v_in));
      var fhSteadyMin = Math.min(Number(ph.fh_u), Number(ph.fh_v_in));
      var hMax = fhSteadyMax + deltaHj;
      var hMin = fhSteadyMin - deltaHj;

      var exceedsPn = hMax > pnHeadM;
      var cavitationRisk = hMin < cavThresh;

      var riskReasons = [];
      if (exceedsPn) {
        exceedPnCnt++;
        riskReasons.push("极值超公称压力(" + hMax.toFixed(1) + "m > " + pnHeadM.toFixed(0) + "m)");
      }
      if (cavitationRisk) {
        cavCnt++;
        riskReasons.push("负压气化风险(" + hMin.toFixed(1) + "m < " + _fmtG(cavThresh) + "m)");
      }

      var riskLevel;
      if (exceedsPn || cavitationRisk) {
        riskLevel = "高风险";
        highCnt++;
      } else if (hMax > pnWarnRatio * pnHeadM || hMin < 0.0 || deltaHj > midSurgeM) {
        riskLevel = "中风险";
        midCnt++;
        if (hMax > pnWarnRatio * pnHeadM) {
          riskReasons.push("极值逼近公称压力(" + (hMax / pnHeadM * 100).toFixed(0) + "% PN)");
        }
        if (hMin < 0.0) {
          riskReasons.push("瞬态负压(" + hMin.toFixed(1) + "m < 0m)");
        }
        if (deltaHj > midSurgeM) {
          riskReasons.push("直接水锤升压较大(" + deltaHj.toFixed(1) + "m)");
        }
      } else {
        riskLevel = "低风险";
        lowCnt++;
      }

      var rA = _roundN(a, 2);
      var rPhase = _roundN(tPhase, 4);
      var rSurge = _roundN(deltaHj, 3);
      var rHmax = _roundN(hMax, 3);
      var rHmin = _roundN(hMin, 3);

      if (rA < minA) minA = rA;
      if (rA > maxA) maxA = rA;
      if (rSurge > maxSurge) maxSurge = rSurge;
      if (rHmax > maxHmax) maxHmax = rHmax;
      if (rHmin < minHmin) minHmin = rHmin;
      sumPhaseS += rPhase;

      records.push({
        pi: pi,
        line_name: pm.line_name || "",
        u_idx: u,
        v_idx: v,
        u_node: nodes[u].node_number,
        v_node: nodes[v].node_number,
        center_len_m: _roundN(cl, 3),
        de_mm: parseInt(ph.de, 10),
        sdr: sdr,
        pn_mpa: pnMpa,
        pn_head_m: pnHeadM,
        di_mm: _roundN(diMm, 3),
        wall_mm: _roundN(wallMm, 3),
        vel_ms: _roundN(vel, 4),
        wave_speed_ms: rA,
        phase_time_s: rPhase,
        delta_h_joukowsky_m: rSurge,
        fh_steady_max_m: _roundN(fhSteadyMax, 3),
        fh_steady_min_m: _roundN(fhSteadyMin, 3),
        h_max_m: rHmax,
        h_min_m: rHmin,
        pn_utilization_pct: pnHeadM > 0 ? _roundN(hMax / pnHeadM * 100.0, 2) : 0.0,
        exceeds_pn: exceedsPn,
        cavitation_risk: cavitationRisk,
        risk_level: riskLevel,
        risk_reasons: riskReasons
      });
    }

    var levelRank = { "高风险": 2, "中风险": 1, "低风险": 0 };
    var topRisks = records.slice().sort(function (a, b) {
      if (levelRank[b.risk_level] !== levelRank[a.risk_level]) {
        return levelRank[b.risk_level] - levelRank[a.risk_level];
      }
      if (b.pn_utilization_pct !== a.pn_utilization_pct) {
        return b.pn_utilization_pct - a.pn_utilization_pct;
      }
      return b.delta_h_joukowsky_m - a.delta_h_joukowsky_m;
    }).slice(0, 10);

    return {
      scope: sc,
      target_node_idx: targetNodeIdx !== undefined ? targetNodeIdx : null,
      params: p,
      summary: {
        pipe_count: records.length,
        wave_speed_min_ms: records.length ? minA : 0.0,
        wave_speed_max_ms: records.length ? maxA : 0.0,
        max_delta_h_j_m: records.length ? maxSurge : 0.0,
        max_h_max_m: records.length ? maxHmax : 0.0,
        min_h_min_m: records.length ? minHmin : 0.0,
        sum_phase_time_s: _roundN(sumPhaseS, 3),
        high_risk_count: highCnt,
        mid_risk_count: midCnt,
        low_risk_count: lowCnt,
        exceed_pn_count: exceedPnCnt,
        cavitation_risk_count: cavCnt
      },
      pipes: records,
      top_risk_pipes: topRisks
    };
  }

  function exportMocInputPackage(bundle, hydDyn, scope, selectedPipes, targetNodeIdx, whParams, opts) {
    var opt = opts || {};
    var valveClosureS = opt.valve_closure_s !== undefined ? Number(opt.valve_closure_s) : 5.0;
    var simDurationS = opt.sim_duration_s !== undefined ? Number(opt.sim_duration_s) : 30.0;
    var courantTarget = opt.courant_target !== undefined ? Number(opt.courant_target) : 1.0;

    var screening = computeWaterHammerScreening(bundle, hydDyn, scope, selectedPipes, targetNodeIdx, whParams);
    var p = screening.params;
    var topo = _buildTopologyCache(bundle);
    var nodes = bundle.nodes;
    var rootIdx = topo.rootIdx;
    var nodeHyd = hydDyn.node_hyd;
    var pipeHyd = hydDyn.pipe_hyd;
    var pipeByPi = topo.pipeByPi;

    var subNodeSet = new Set();
    for (var i = 0; i < screening.pipes.length; i++) {
      subNodeSet.add(screening.pipes[i].u_idx);
      subNodeSet.add(screening.pipes[i].v_idx);
    }

    var minTrav = Infinity;
    for (var j = 0; j < screening.pipes.length; j++) {
      var rp = screening.pipes[j];
      if (rp.wave_speed_ms > 0 && rp.center_len_m > 0) {
        var tv = rp.center_len_m / rp.wave_speed_ms;
        if (tv < minTrav) minTrav = tv;
      }
    }
    if (!Number.isFinite(minTrav)) minTrav = 0.05;
    var dtRec = _roundN(Math.max(0.002, Math.min(0.05, minTrav * courantTarget)), 4);

    var inDeg = Object.create(null);
    var outDeg = Object.create(null);
    var sortedNodes = Array.from(subNodeSet).sort(function (a, b) { return a - b; });
    for (var s0 = 0; s0 < sortedNodes.length; s0++) {
      inDeg[sortedNodes[s0]] = 0;
      outDeg[sortedNodes[s0]] = 0;
    }
    for (var s1 = 0; s1 < screening.pipes.length; s1++) {
      outDeg[screening.pipes[s1].u_idx]++;
      inDeg[screening.pipes[s1].v_idx]++;
    }

    var mocNodes = [];
    var boundaries = [];
    for (var nI = 0; nI < sortedNodes.length; nI++) {
      var ni = sortedNodes[nI];
      var nd = nodes[ni];
      var nh = nodeHyd[ni];
      var btype;
      if (ni === rootIdx || inDeg[ni] === 0) btype = "constant_head_reservoir";
      else if (nh.prv_mode === "break_tank") btype = "break_pressure_tank";
      else if (nh.prv_mode !== "none") btype = "prv_node";
      else if (outDeg[ni] === 0) btype = "terminal_valve_or_demand";
      else btype = nh.demand_ls > 0 ? "junction_with_demand" : "junction";

      mocNodes.push({
        node_idx: ni,
        node_number: nd.node_number,
        well_type: nd.well_type || "",
        x: Number(nd.x),
        y: Number(nd.y),
        ground_elev_m: Number(nh.ground_elev),
        pipe_elev_m: Number(nh.pipe_elev),
        steady_hgl_in_m: Number(nh.hgl_in),
        steady_hgl_out_m: Number(nh.hgl),
        steady_fh_m: Number(nh.fh),
        steady_demand_ls: Number(nh.demand_ls),
        boundary_type: btype
      });

      if (btype === "constant_head_reservoir" || btype === "break_pressure_tank" ||
          btype === "prv_node" || btype === "terminal_valve_or_demand") {
        var bRec = {
          node_idx: ni,
          node_number: nd.node_number,
          type: btype,
          steady_hgl_m: Number(nh.hgl)
        };
        if (btype === "terminal_valve_or_demand") {
          bRec.valve_closure_curve = {
            type: "linear_closure",
            t_start_s: 0.0,
            t_close_s: valveClosureS,
            tau_points: [[0.0, 1.0], [valveClosureS, 0.0]]
          };
        } else if (btype === "prv_node" || btype === "break_pressure_tank") {
          bRec.prv_mode = nh.prv_mode;
          bRec.prv_value_m = Number(nh.prv_value);
        }
        boundaries.push(bRec);
      }
    }

    var mocPipes = [];
    for (var pI = 0; pI < screening.pipes.length; pI++) {
      var r = screening.pipes[pI];
      var ph = pipeHyd[r.pi];
      var cl = r.center_len_m;
      var a = r.wave_speed_ms;
      var nx = Math.max(1, Math.round(cl / Math.max(a * dtRec, 1e-6)));
      var vMs = Number(ph.vel);
      var diM = Number(ph.di_mm) / 1000.0;
      var fEq = (vMs > 1e-6 && cl > 1e-6)
        ? (Number(ph.hw) * 2.0 * Number(p.g) * diM / (cl * vMs * vMs))
        : 0.02;
      var pMeta = pipeByPi[r.pi];
      var elevProfile = (pMeta && pMeta.profile_samples)
        ? pMeta.profile_samples.map(function (s) { return { frac: s.frac, pipe_z_m: s.pipe_z }; })
        : [
            { frac: 0.0, pipe_z_m: Number(nodeHyd[r.u_idx].pipe_elev) },
            { frac: 1.0, pipe_z_m: Number(nodeHyd[r.v_idx].pipe_elev) }
          ];
      mocPipes.push({
        pi: r.pi,
        line_name: r.line_name,
        u_idx: r.u_idx,
        v_idx: r.v_idx,
        u_node: r.u_node,
        v_node: r.v_node,
        length_m: cl,
        de_mm: r.de_mm,
        wall_mm: r.wall_mm,
        di_mm: r.di_mm,
        sdr: r.sdr,
        pn_head_m: r.pn_head_m,
        wave_speed_ms: a,
        suggested_reaches_nx: nx,
        steady_q_ls: Number(ph.q_ls),
        steady_vel_ms: vMs,
        darcy_f_equiv: _roundN(fEq, 6),
        hazen_williams_ch: Number(hydDyn.params.ch),
        elev_profile: elevProfile
      });
    }

    return {
      schema_version: "moc-input-v1.0",
      scope: screening.scope,
      target_node_idx: screening.target_node_idx,
      steady_condition: hydDyn.condition,
      steady_mode: hydDyn.mode,
      fluid_and_pipe_params: p,
      simulation_control: {
        sim_duration_s: simDurationS,
        valve_closure_s: valveClosureS,
        dt_recommended_s: dtRec,
        courant_target: courantTarget,
        cavitation_model: "discrete_vapor_cavity_model_dvcm"
      },
      screening_summary: screening.summary,
      nodes: mocNodes,
      pipes: mocPipes,
      boundaries: boundaries
    };
  }

  return {
    GB_WALL_THICKNESS: GB_WALL_THICKNESS,
    SDR_ORDER: SDR_ORDER,
    SDR_PN_MPA: SDR_PN_MPA,
    PARAM_LABELS_ZH: PARAM_LABELS_ZH,
    PRV_MODE_LABELS_ZH: PRV_MODE_LABELS_ZH,
    DEFAULT_WH_PARAMS: DEFAULT_WH_PARAMS,
    solveHydraulics: solveHydraulics,
    computeZones: computeZones,
    computeNodeSensitivity: computeNodeSensitivity,
    computeAttribution: computeAttribution,
    computePathProfile: computePathProfile,
    computeWaveSpeed: computeWaveSpeed,
    computeWaterHammerScreening: computeWaterHammerScreening,
    exportMocInputPackage: exportMocInputPackage
  };
});
