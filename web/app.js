/**
 * 供水管网 3D 水力工作台 — 前端三维可视化 + 2D 纵断面 + 实时归因交互主控
 * 纯经典全局脚本（无 ES Module import），兼容本地工作台模式与单文件 file:// 离线分享模式。
 */
(function () {
  "use strict";

  var Solver = window.PipeHydraulicSolver;
  var IS_OFFLINE = typeof window.__OFFLINE_BUNDLE__ !== "undefined" && window.__OFFLINE_BUNDLE__ !== null;
  var BACKEND_AVAILABLE = !IS_OFFLINE;

  // =========================================================================
  // 1. 自由水头 6 档色带定义（支持用户实时自定义与 localStorage 持久化）
  // =========================================================================
  var FH_PALETTE_STORAGE_KEY = "pipe_workbench_fh_colors_v1";

  var DEFAULT_FH_STOPS = [
    { max: 0,        color: "#D900FF", label: "<0m 负压" },
    { max: 16,       color: "#2B8CBE", label: "0~16m 欠压" },
    { max: 40,       color: "#4ADE80", label: "16~40m 达标" },
    { max: 70,       color: "#15803D", label: "40~70m 偏高" },
    { max: 100,      color: "#FACC15", label: "70~100m 高压" },
    { max: Infinity, color: "#EF4444", label: ">100m 超压" }
  ];

  // 旧版暖红阶预设（供喜欢暖红阶的用户一键切换）
  var WARM_RED_FH_COLORS = ["#D900FF", "#2B8CBE", "#FEE08B", "#F46D43", "#D73027", "#7F0025"];

  var FH_STOPS = DEFAULT_FH_STOPS.map(function (st) {
    return { max: st.max, color: st.color, label: st.label };
  });

  function normalizeHexColor(val, fallback) {
    var s = String(val || "").trim();
    if (/^#[0-9a-fA-F]{6}$/.test(s)) return s.toUpperCase();
    return fallback;
  }

  function loadSavedFhColors() {
    try {
      if (typeof window.localStorage === "undefined") return;
      var raw = window.localStorage.getItem(FH_PALETTE_STORAGE_KEY);
      if (!raw) return;
      var arr = JSON.parse(raw);
      if (Array.isArray(arr) && arr.length === FH_STOPS.length) {
        for (var i = 0; i < FH_STOPS.length; i++) {
          FH_STOPS[i].color = normalizeHexColor(arr[i], DEFAULT_FH_STOPS[i].color);
        }
      }
    } catch (_e) {
      // 离线 file:// 或隐私模式下忽略存储异常
    }
  }

  function saveFhColors() {
    try {
      if (typeof window.localStorage === "undefined") return;
      var arr = FH_STOPS.map(function (st) { return st.color; });
      window.localStorage.setItem(FH_PALETTE_STORAGE_KEY, JSON.stringify(arr));
    } catch (_e) {
      // 忽略存储异常
    }
  }

  loadSavedFhColors();

  function colorForFh(fh) {
    if (fh < 0) return FH_STOPS[0].color;
    if (state && state.fhGradientMode) {
      if (fh < 16) return lerpHex(FH_STOPS[1].color, FH_STOPS[2].color, fh / 16.0);
      if (fh < 40) return lerpHex(FH_STOPS[2].color, FH_STOPS[3].color, (fh - 16.0) / 24.0);
      if (fh < 70) return lerpHex(FH_STOPS[3].color, FH_STOPS[4].color, (fh - 40.0) / 30.0);
      if (fh < 100) return lerpHex(FH_STOPS[4].color, FH_STOPS[5].color, (fh - 70.0) / 30.0);
      return FH_STOPS[5].color;
    }
    if (fh < 16) return FH_STOPS[1].color;
    if (fh < 40) return FH_STOPS[2].color;
    if (fh < 70) return FH_STOPS[3].color;
    if (fh < 100) return FH_STOPS[4].color;
    return FH_STOPS[5].color;
  }

  function buildFhGradientCss() {
    return "linear-gradient(90deg, " +
      FH_STOPS[1].color + " 0%, " +
      FH_STOPS[2].color + " 25%, " +
      FH_STOPS[3].color + " 50%, " +
      FH_STOPS[4].color + " 75%, " +
      FH_STOPS[5].color + " 100%)";
  }

  function formatRefHeadNum(v) {
    var n = Number(v);
    if (!Number.isFinite(n)) return "0";
    return Math.abs(n - Math.round(n)) < 1e-6 ? String(Math.round(n)) : n.toFixed(1);
  }

  function colorForVel(vel, qLs) {
    if (qLs <= 0) return "#64748b";
    if (vel < 0.3) return "#38bdf8";
    if (vel <= 0.8) return "#22c55e";
    if (vel <= 1.2) return "#f59e0b";
    return "#ef4444";
  }

  function colorForDe(de) {
    if (de <= 40) return "#60a5fa";
    if (de <= 63) return "#34d399";
    if (de <= 90) return "#facc15";
    if (de <= 125) return "#fb923c";
    return "#f43f5e";
  }

  function colorForSdr(sdr) {
    if (sdr === "SDR11") return "#ef4444";
    if (sdr === "SDR13.6") return "#f97316";
    if (sdr === "SDR17") return "#38bdf8";
    if (sdr === "SDR21") return "#22c55e";
    return "#a78bfa";
  }

  function colorForWh(riskLevel) {
    if (riskLevel === "高风险") return "#ef4444";
    if (riskLevel === "中风险") return "#f59e0b";
    return "#22c55e";
  }

  function colorForDeltaFh(dfh) {
    var mag = Math.min(1.0, Math.abs(dfh) / 30.0);
    if (dfh >= 0) {
      // 升压：浅粉 -> 鲜红
      return lerpHex("#fca5a5", "#dc2626", 0.25 + 0.75 * mag);
    }
    // 降压：冰蓝 -> 深钴蓝
    return lerpHex("#93c5fd", "#1d4ed8", 0.25 + 0.75 * mag);
  }

  function colorForSensitivity(valHh, minValHh) {
    var denom = Math.max(1e-6, Math.abs(minValHh));
    var t = Math.min(1.0, Math.abs(valHh) / denom);
    return lerpHex("#fde047", "#dc2626", t);
  }

  function colorForHgl(hgl, minHgl, maxHgl) {
    var span = Math.max(1.0, maxHgl - minHgl);
    var t = Math.max(0.0, Math.min(1.0, (hgl - minHgl) / span));
    if (t < 0.5) return lerpHex("#38bdf8", "#facc15", t * 2);
    return lerpHex("#facc15", "#ef4444", (t - 0.5) * 2);
  }

  function lerpHex(hexA, hexB, t) {
    var a = parseInt(hexA.slice(1), 16);
    var b = parseInt(hexB.slice(1), 16);
    var ar = (a >> 16) & 255, ag = (a >> 8) & 255, ab = a & 255;
    var br = (b >> 16) & 255, bg = (b >> 8) & 255, bb = b & 255;
    var r = Math.round(ar + (br - ar) * t);
    var g = Math.round(ag + (bg - ag) * t);
    var bl = Math.round(ab + (bb - ab) * t);
    return "#" + ((1 << 24) + (r << 16) + (g << 8) + bl).toString(16).slice(1);
  }

  // =========================================================================
  // 2. 全局应用状态
  // =========================================================================
  var state = {
    bundle: null,
    origin: { x: 0, y: 0, z: 0 },
    pipeByPi: Object.create(null),
    nodeToInPipe: [],
    nodeConnectedPipes: [],
    leafNodeSet: new Set(),
    children: [],
    parentEdge: [],
    condition: "dynamic",   // dynamic | static
    mode: "check",          // check | design
    colorMetric: "fh",      // fh | hgl | vel | de | sdr | wh
    fhGradientMode: false,  // false: 分段着色 | true: 自由水头连续渐变
    viewMode: "3d",         // 3d | 2d
    navTool: "rotate",      // rotate | pan
    yaw2dDeg: 0,            // 2D 平面旋转角 (-180 ~ +180)
    zExag: 3.5,
    pipeScale: 1.8,         // 管线视觉粗细倍率 (0.6 ~ 3.5)
    nodeScale: 1.0,         // 3D 节点大小倍率 (0.5 ~ 2.5)
    curtainRefHeadM: 40,    // 立体幕墙与纵断面水头参考线高度 (m)
    spotlightOn: false,
    prevGroupCount: 0,

    // 纵断面 ↔ 3D 实时联动缓存
    profileSpatialPts: [],
    profHoverSample: null,
    profLockSample: null,

    // 当前编辑场景
    scenario: {
      global_params: {},
      pipe_overrides: {},
      node_prvs: {},
      node_hh_overrides: {},
      zone_names: {},
      custom_zones: []
    },

    // 当前计算结果
    hydDyn: null,
    hydSta: null,
    hydCurr: null,
    zones: null,
    attribution: null,
    profile: null,
    whRes: null,
    whMapByPi: Object.create(null),
    sensitivityRes: null,   // 激活灵敏度热力图时非空

    // 交互选择
    selectedNodeIdx: null,
    selectedPipePi: null,
    profileTargetIdx: null,
    highlightedZoneIds: new Set(),
    activeZoneLayerTab: "pressure_zones",
    whScope: "whole_network",
    whManualPipes: new Set(),
    whParams: { ep_mpa: 1000.0, kw_gpa: 2.1 },
    whValveClosureS: 5.0,

    // 底部视图切换 & GB/T 50265-2022 阀间水锤 MOC 状态
    bottomView: "profile",    // profile | wh_moc
    whValveWells: [],
    whValveMap: Object.create(null),
    whBatchScreening: null,
    whBatchLoadedOnce: false,
    whBatchLoading: false,
    whBatchFilter: "all",     // all | fail | warn | pass
    whBatchCloseTimeS: 3.0,
    whNetMinTimeLoading: false,
    whNetMinTimeRes: null,
    whNetMinTimeMap: Object.create(null),
    whSegMinTimeLoading: false,
    whSegMinTimeRes: null,
    whUpValveIdx: null,
    whDownValveIdx: null,
    whActiveSeg: null,
    whMocCfg: {
      operation: "close",     // close | open
      closureMode: "linear",  // linear | two_stage
      stage1TimeRatio: 0.30,
      stage1Tau: 0.30,
      actionTimeS: 3.0,
      ratedPressureM: null,
      airValveEnabled: false,
      reliefValveEnabled: false,
      reliefSetFhM: null,
      compareProtection: true
    },
    whMocRes: null,
    whMocRunning: false,
    whFocus3D: false,

    // 图层显隐
    layers: {
      basemap: false,
      grid: true,
      tin: true,
      wire: false,
      tinAlpha: true,
      nodes: true,
      hazards: true,
      curtain: true,
      curtainRefHead: true,
      labels: true,
      customZones: true
    },

    // v1.7 3D/2D 高清卫星底图 & .ovmap 自定义地图状态（默认 100% 实心 3D 真山体沙盘质感）
    basemapOpacity: 1.0,
    basemapDx: 0,
    basemapDy: 0,
    basemapMeta: null,
    basemapImageUrl: null,
    basemapDem: null,
    basemapRecommendedBounds: null,
    basemapTileRootRel: "",
    basemapLoading: false,
    ovmapPack: null,

    // v1.6 源文件持久化保存状态
    lastSavedSig: "",
    projectSaving: false,
    saveFlashTimer: null
  };

  // 管线视觉微抬高偏置（局部 Z 轴 +2.0m，紧贴地形表面略上方，绝不影响真实高程计算与读数）
  var PIPE_VISUAL_Z_OFFSET = 2.0;
  var NODE_VISUAL_Z_OFFSET = 4.5;
  // 3D 卫星山体相对精确地面局部下沉 0.35m，避免埋地管线与地表产生 Z-fighting 穿模
  var BASEMAP_TERRAIN_Z_SINK = 0.35;

  // Three.js 核心句柄
  var gfx = {
    container: null,
    renderer: null,
    scene: null,
    perspCam: null,
    orthoCam: null,
    camera: null,
    controls: null,
    raycaster: null,
    mouseNdc: null,
    clock: null,

    tinMesh: null,
    tinWire: null,
    tinGeom: null,
    tinBaseVerts: null,
    tinBounds: null,
    tinBasemapMode: false,
    basemapTex: null,
    basemapPlaneMesh: null,
    basemapDemLz: null,
    basemapBaseUvs: null,
    basemapLastZExag: null,
    refGridGroup: null,
    refGridBaseZ: -10,

    // 管段实例池
    segMeta: [],              // [{ pi, p0:[lx,ly,lz], p1:[lx,ly,lz], isLast }]
    activePipeMesh: null,
    dimmedPipeMesh: null,
    activePipeColorReady: false,
    indirectDashGroup: null,

    // 节点与特效组
    nodeGroup: null,
    nodeMeshes: [],
    prvRingGroup: null,
    prvRingEntries: [],
    hazardGroup: null,
    hazardMeshes: [],
    beaconGroup: null,
    curtainGroup: null,
    customZoneGroup: null,
    whOverlayGroup: null,
    whTagPositions: { valve: null, max: null, min: null },
    selectHighlightMesh: null,

    // 纵断面 ↔ 3D 联动彩色标线
    profileCursorGroup: null,
    profHoverMarker: null,
    profLockMarker: null,

    // 相机飞行动画与 2D 旋转交互
    flyAnim: null,
    needsLabelUpdate: true,
    needsNodeScaleUpdate: true,
    lastNodeScaleUpdateMs: 0,
    hoverHit: null,
    isPointerDown: false,
    pointerDownButton: 0,
    pointerDownPos: { x: 0, y: 0 },
    rightDownPos: { x: 0, y: 0 },
    contextMenuNodeIdx: null,
    is2DRotating: false,
    rot2dStartX: 0,
    rot2dStartYaw: 0,
    boundCenter: null,
    boundRadius: 1500
  };

  // 2D 纵断面交互缓存
  var profView = {
    canvas: null,
    ctx: null,
    pad: { left: 54, right: 20, top: 20, bottom: 32 },
    hoverX: null,
    minSta: 0,
    maxSta: 1,
    minElev: 0,
    maxElev: 1
  };

  // 水锤瞬态双图 (MOC) 交互缓存
  var whChartsView = {
    envCanvas: null,
    envCtx: null,
    envHoverX: null,
    envPad: { left: 50, right: 16, top: 14, bottom: 26 },
    tsCanvas: null,
    tsCtx: null,
    tsHoverX: null,
    tsPad: { left: 46, right: 44, top: 14, bottom: 26 }
  };

  // =========================================================================
  // 3. 工具函数 (DOM / Toast / Download / Escaping)
  // =========================================================================
  function $(id) { return document.getElementById(id); }

  function escHtml(str) {
    return String(str === null || str === undefined ? "" : str)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function showToast(msg, type) {
    var box = $("toast-container");
    if (!box) return;
    var el = document.createElement("div");
    el.className = "toast " + (type || "");
    el.textContent = msg;
    box.appendChild(el);
    setTimeout(function () {
      if (el.parentNode) el.parentNode.removeChild(el);
    }, 3600);
  }

  function downloadBlob(content, filename, mime) {
    var blob = content instanceof Blob ? content : new Blob([content], { type: mime || "application/octet-stream" });
    var url = URL.createObjectURL(blob);
    var a = document.createElement("a");
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    setTimeout(function () {
      document.body.removeChild(a);
      URL.revokeObjectURL(url);
    }, 200);
  }

  function localToThree(lx, ly, lz, zExag) {
    return new THREE.Vector3(lx, lz * (zExag !== undefined ? zExag : state.zExag), -ly);
  }

  function worldToThree(wx, wy, wz, zExag) {
    var o = state.origin;
    return localToThree(wx - o.x, wy - o.y, wz - o.z, zExag);
  }

  function pipeVisualRadius(de) {
    // 清晰高可读管径映射（在 3km 视野下清晰分辨各支干管水压色，配合管线粗细滑块动态调节）
    var base = 2.0 + Math.log(Math.max(20, de) / 20.0) * 1.85;
    return base * state.pipeScale;
  }

  function formatStation(sta) {
    var s = Math.max(0, Number(sta) || 0);
    var km = Math.floor(s / 1000);
    var rem = (s % 1000).toFixed(0);
    while (rem.length < 3) rem = "0" + rem;
    return "K" + km + "+" + rem;
  }

  function fileToBase64(file) {
    return file.arrayBuffer().then(function (buf) {
      var bytes = new Uint8Array(buf);
      var binStr = "";
      var chunk = 0x8000;
      for (var c = 0; c < bytes.length; c += chunk) {
        binStr += String.fromCharCode.apply(null, bytes.subarray(c, c + chunk));
      }
      return btoa(binStr);
    });
  }

  // =========================================================================
  // 4. 初始化加载（离线内嵌 vs 本地后端 REST API）
  // =========================================================================
  async function initApp() {
    try {
      var bundle = null;
      if (IS_OFFLINE) {
        bundle = window.__OFFLINE_BUNDLE__;
        BACKEND_AVAILABLE = false;
        if (window.__OFFLINE_SCENARIO__ && typeof window.__OFFLINE_SCENARIO__ === "object") {
          var osc = window.__OFFLINE_SCENARIO__;
          state.scenario = {
            global_params: osc.global_params || {},
            pipe_overrides: osc.pipe_overrides || {},
            node_prvs: osc.node_prvs || {},
            node_hh_overrides: osc.node_hh_overrides || {},
            zone_names: osc.zone_names || {},
            custom_zones: osc.custom_zones || []
          };
        }
        if (window.__OFFLINE_OPTIONS__ && typeof window.__OFFLINE_OPTIONS__ === "object") {
          if (window.__OFFLINE_OPTIONS__.condition) state.condition = window.__OFFLINE_OPTIONS__.condition;
          if (window.__OFFLINE_OPTIONS__.mode) state.mode = window.__OFFLINE_OPTIONS__.mode;
        }
      } else {
        try {
          var resp = await fetch("/api/bundle");
          if (!resp.ok) throw new Error("HTTP " + resp.status);
          bundle = await resp.json();
          BACKEND_AVAILABLE = true;
        } catch (err) {
          // 降级尝试相对静态路径（方便开发预览）
          var fb = await fetch("../data/workbench_bundle.json");
          if (!fb.ok) throw new Error("无法加载工作台数据包（/api/bundle 失败：" + err.message + "）");
          bundle = await fb.json();
          BACKEND_AVAILABLE = false;
        }
      }

      setupBundle(bundle);
      var restoreInfo = { restored: false, changeCount: 0, savedAt: "" };
      if (!(IS_OFFLINE && window.__OFFLINE_SCENARIO__ && typeof window.__OFFLINE_SCENARIO__ === "object")) {
        restoreInfo = restoreSavedScenarioFromBundle(bundle);
      } else {
        state.lastSavedSig = computeSaveStateSignature();
      }
      configureRunModeUI();
      syncConditionModeButtons();
      initThreeScene();
      initProfileCanvas();
      initWhChartsCanvases();
      bindUIEvents();
      bindBasemapUIEvents();

      // 首次求解与渲染
      recomputeAll(true);
      updateSaveButtonUI();
      resetCameraView(false);
      animateLoop();

      if (restoreInfo.restored) {
        showToast(
          "已自动恢复上次保存的修改（共 " + restoreInfo.changeCount + " 项改动" +
            (restoreInfo.savedAt ? (" · 保存于 " + restoreInfo.savedAt) : "") + "）",
          "success"
        );
      }

      // 自动查询当前工程卫星底图缓存（若已有缓存则自动加载显示 3D 起伏卫星真山体）
      if (BACKEND_AVAILABLE) {
        loadBasemapStatus(true);
      } else {
        updateBasemapUIControls();
      }
    } catch (e) {
      console.error(e);
      showToast("初始化失败：" + e.message, "error");
    }
  }

  function setupBundle(bundle) {
    state.bundle = bundle;
    state.origin = bundle.meta.origin;

    var nNodes = bundle.nodes.length;
    state.children = new Array(nNodes);
    state.parentEdge = new Array(nNodes);
    state.nodeToInPipe = new Array(nNodes);
    state.nodeConnectedPipes = new Array(nNodes);
    for (var i = 0; i < nNodes; i++) {
      state.children[i] = [];
      state.parentEdge[i] = null;
      state.nodeToInPipe[i] = null;
      state.nodeConnectedPipes[i] = [];
    }
    state.pipeByPi = Object.create(null);
    for (var j = 0; j < bundle.pipes.length; j++) {
      var p = bundle.pipes[j];
      state.pipeByPi[p.pi] = p;
    }
    var ordered = bundle.topology.ordered_pipe_rows;
    for (var k = 0; k < ordered.length; k++) {
      var pi = ordered[k];
      var pm = state.pipeByPi[pi];
      state.children[pm.u_dir].push([pm.v_dir, pi, pm.center_len]);
      state.parentEdge[pm.v_dir] = [pm.u_dir, pi, pm.center_len];
      state.nodeToInPipe[pm.v_dir] = pi;
      state.nodeConnectedPipes[pm.u_dir].push(pi);
      state.nodeConnectedPipes[pm.v_dir].push(pi);
    }

    // 默认选中主干末端 JSFM-25（或首个最末端节点）作为初始纵断面目标
    var mainEnd = bundle.nodes.find(function (n) { return n.node_number === "JSFM-25"; });
    var leaves = (bundle.topology && bundle.topology.leaves && bundle.topology.leaves.length)
      ? bundle.topology.leaves
      : [Math.max(0, nNodes - 1)];
    state.leafNodeSet = new Set(leaves);
    var defTarget = mainEnd ? mainEnd.idx : leaves[0];
    state.profileTargetIdx = defTarget;
    state.selectedNodeIdx = defTarget;
    state.selectedPipePi = state.nodeToInPipe[defTarget];

    // 更新标题与统计
    var projName = bundle.active_project_name || (bundle.meta && (bundle.meta.project_name || bundle.meta.title)) || "山区示范村（演示基准）";
    var fullTitle = projName.indexOf("工作台") !== -1 ? projName : (projName + " · 3D 水力工作台");
    if ($("brand-title")) $("brand-title").textContent = fullTitle;
    document.title = fullTitle + " v1.7";
    var totalHh = (bundle.baseline_results && bundle.baseline_results.dynamic && bundle.baseline_results.dynamic.summary)
      ? bundle.baseline_results.dynamic.summary.total_hh
      : (bundle.params ? bundle.params.total_hh : 0);
    $("brand-stats").textContent = nNodes + "节点 / " + bundle.pipes.length + "管 / " + totalHh + "户";

    // 更新隐患数量显示
    var sa = (bundle.terrain && bundle.terrain.spatial_audit) || { crest_count: 0, trough_count: 0, crests: [], troughs: [] };
    var hCnt = (sa.crest_count || 0) + (sa.trough_count || 0);
    $("hazard-cnt-lbl").textContent = (sa.crest_count || 0) + "凸峰/" + (sa.trough_count || 0) + "深谷";
    $("hazard-btn-cnt").textContent = String(hCnt);
    populateHazardPopover();
    populateGlobalParamInputs();
    buildValveWellIndex();
  }

  function configureRunModeUI() {
    var badge = $("run-mode-badge");
    var hash = (state.bundle && state.bundle.meta && state.bundle.meta.baseline_hash) || "unknown";
    if (IS_OFFLINE) {
      badge.classList.add("offline");
      badge.textContent = "离线预览模式 · 非正式计算书 · Hash: " + hash;
    } else if (BACKEND_AVAILABLE) {
      badge.classList.remove("offline");
      badge.textContent = "交互预览值（以一键回灌正式 Excel 计算书为准）· Hash: " + hash;
    } else {
      badge.classList.add("offline");
      badge.textContent = "静态预览模式（未连接后端）· Hash: " + hash;
    }

    var offlineTip = "请在本地工作台模式下使用（启动 server.py 后可用）";
    ["btn-export-excel", "btn-export-offline", "btn-scen-save-server"].forEach(function (id) {
      var el = $(id);
      if (el) {
        el.disabled = !BACKEND_AVAILABLE;
        if (!BACKEND_AVAILABLE) el.title = offlineTip;
      }
    });
    var dwgBtn = $("btn-prof-dwg-modal");
    if (dwgBtn) {
      dwgBtn.disabled = !BACKEND_AVAILABLE;
      dwgBtn.title = BACKEND_AVAILABLE
        ? "打开标准纵断面 CAD/DWG 成图设置（支持全网成套 A2/A3 与自定义比例）"
        : "请在本地工作台模式下导出 CAD/DWG";
    }
    var projBtn = $("btn-project-switch");
    if (projBtn) {
      projBtn.disabled = !BACKEND_AVAILABLE;
      projBtn.title = BACKEND_AVAILABLE
        ? "切换已缓存项目或导入本地 V2 项目"
        : "请在本地工作台模式下切换项目";
    }
    var bmTopBtn = $("btn-open-basemap");
    if (bmTopBtn) {
      bmTopBtn.disabled = !BACKEND_AVAILABLE;
      bmTopBtn.title = BACKEND_AVAILABLE
        ? "配置 3D/2D 高清卫星底图（Esri / 第三方 .ovmap / 自定义 XYZ / 本地 GeoTIFF）"
        : "请在本地工作台模式下使用卫星底图功能（启动 server.py 后可用）";
    }
    var bmCfgBtn = $("btn-basemap-config");
    if (bmCfgBtn) {
      bmCfgBtn.disabled = !BACKEND_AVAILABLE;
      if (!BACKEND_AVAILABLE) bmCfgBtn.title = offlineTip;
    }
  }

  function syncConditionModeButtons() {
    document.querySelectorAll("#cond-group .seg-btn").forEach(function (b) {
      b.classList.toggle("active", b.dataset.cond === state.condition);
    });
    document.querySelectorAll("#mode-group .seg-btn").forEach(function (b) {
      b.classList.toggle("active", b.dataset.mode === state.mode);
    });
  }

  function buildScenarioPayload() {
    return Object.assign(
      { baseline_hash: state.bundle ? state.bundle.meta.baseline_hash : "" },
      state.scenario
    );
  }

  function stableSerialize(val) {
    if (val === null || val === undefined) return "null";
    if (typeof val !== "object") return JSON.stringify(val);
    if (Array.isArray(val)) {
      return "[" + val.map(stableSerialize).join(",") + "]";
    }
    var keys = Object.keys(val).sort();
    var parts = [];
    for (var i = 0; i < keys.length; i++) {
      var k = keys[i];
      if (val[k] === undefined) continue;
      parts.push(JSON.stringify(k) + ":" + stableSerialize(val[k]));
    }
    return "{" + parts.join(",") + "}";
  }

  function computeSaveStateSignature() {
    var sc = state.scenario || {};
    return stableSerialize({
      global_params: sc.global_params || {},
      pipe_overrides: sc.pipe_overrides || {},
      node_prvs: sc.node_prvs || {},
      node_hh_overrides: sc.node_hh_overrides || {},
      zone_names: sc.zone_names || {},
      custom_zones: sc.custom_zones || [],
      solve_mode: state.mode || "check"
    });
  }

  function countScenarioEdits(sc) {
    if (!sc || typeof sc !== "object") return 0;
    return (
      Object.keys(sc.global_params || {}).length +
      Object.keys(sc.pipe_overrides || {}).length +
      Object.keys(sc.node_prvs || {}).length +
      Object.keys(sc.node_hh_overrides || {}).length +
      Object.keys(sc.zone_names || {}).length +
      (Array.isArray(sc.custom_zones) ? sc.custom_zones.length : 0)
    );
  }

  function updateSaveButtonUI() {
    var btn = $("btn-save-project");
    var lbl = $("btn-save-project-label");
    var dot = $("save-dirty-dot");
    if (!btn) return;
    if (state.projectSaving) {
      btn.disabled = true;
      btn.classList.remove("saved-flash");
      if (lbl) lbl.textContent = "⏳ 保存中...";
      if (dot) dot.classList.add("hidden");
      return;
    }
    btn.disabled = false;
    var isDirty = computeSaveStateSignature() !== state.lastSavedSig;
    if (isDirty) {
      if (state.saveFlashTimer) {
        clearTimeout(state.saveFlashTimer);
        state.saveFlashTimer = null;
      }
      btn.classList.remove("saved-flash");
      btn.classList.add("dirty");
      if (lbl) lbl.textContent = "💾 保存修改 *";
      if (dot) dot.classList.remove("hidden");
      btn.title = "存在未保存的修改，点击或按 Ctrl+S 保存至工程源文件";
    } else {
      btn.classList.remove("dirty");
      if (dot) dot.classList.add("hidden");
      if (!state.saveFlashTimer) {
        btn.classList.remove("saved-flash");
        if (lbl) lbl.textContent = "💾 保存修改";
      }
      btn.title = BACKEND_AVAILABLE
        ? "当前修改已与工程源文件同步 (Ctrl+S)"
        : "当前为离线只读预览，请通过 启动3D水力工作台.bat 启动本地服务后即可保存至源文件";
    }
  }

  function restoreSavedScenarioFromBundle(bundle) {
    var ss = bundle && bundle.saved_scenario;
    if (!ss || typeof ss !== "object") {
      state.lastSavedSig = computeSaveStateSignature();
      return { restored: false, changeCount: 0, savedAt: "" };
    }
    var gp = Object.assign({}, ss.param_overrides || {}, ss.global_params || {});
    var prvs = Object.assign({}, ss.prv_overrides || {}, ss.node_prvs || {});
    var restoredScen = {
      global_params: gp,
      pipe_overrides: ss.pipe_overrides ? Object.assign({}, ss.pipe_overrides) : {},
      node_prvs: prvs,
      node_hh_overrides: ss.node_hh_overrides ? Object.assign({}, ss.node_hh_overrides) : {},
      zone_names: ss.zone_names ? Object.assign({}, ss.zone_names) : {},
      custom_zones: Array.isArray(ss.custom_zones) ? ss.custom_zones.slice() : []
    };
    var cnt = countScenarioEdits(restoredScen);
    var savedMode = ss.solve_mode || ss.mode;
    var hasModeChange = (savedMode === "check" || savedMode === "design");
    if (cnt === 0 && !hasModeChange) {
      state.lastSavedSig = computeSaveStateSignature();
      return { restored: false, changeCount: 0, savedAt: "" };
    }

    state.scenario = restoredScen;
    if (savedMode === "check" || savedMode === "design") {
      state.mode = savedMode;
    }
    if (ss.condition === "dynamic" || ss.condition === "static") {
      state.condition = ss.condition;
    }
    var nNodes = (bundle.nodes && bundle.nodes.length) || 0;
    if (Number.isInteger(ss.profile_target_idx) && ss.profile_target_idx >= 0 && ss.profile_target_idx < nNodes) {
      state.profileTargetIdx = ss.profile_target_idx;
      state.selectedNodeIdx = ss.profile_target_idx;
      state.selectedPipePi = state.nodeToInPipe[ss.profile_target_idx];
    }
    populateGlobalParamInputs();
    state.lastSavedSig = computeSaveStateSignature();
    return {
      restored: cnt > 0,
      changeCount: Number(ss.change_count) > 0 ? Number(ss.change_count) : cnt,
      savedAt: ss.saved_at ? String(ss.saved_at) : ""
    };
  }

  async function saveProjectStateToSource() {
    if (!BACKEND_AVAILABLE) {
      showToast("当前为离线只读预览，请通过 启动3D水力工作台.bat 启动本地服务后即可保存至源文件", "warn");
      return;
    }
    if (state.projectSaving) return;

    state.projectSaving = true;
    updateSaveButtonUI();
    try {
      var resp = await fetch("/api/project/save-state", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          scenario: buildScenarioPayload(),
          solve_mode: state.mode,
          condition: state.condition,
          profile_target_idx: state.profileTargetIdx
        })
      });
      var data = await resp.json();
      if (!resp.ok || !data || data.ok === false) {
        throw new Error((data && (data.error || data.detail)) || ("HTTP " + resp.status));
      }
      if (state.bundle) {
        if (data.saved_scenario) state.bundle.saved_scenario = data.saved_scenario;
        else delete state.bundle.saved_scenario;
      }
      state.lastSavedSig = computeSaveStateSignature();
      showToast(data.message || "已保存全部修改至工程源文件", "success");

      var btn = $("btn-save-project");
      var lbl = $("btn-save-project-label");
      if (state.saveFlashTimer) clearTimeout(state.saveFlashTimer);
      if (btn && lbl) {
        btn.classList.add("saved-flash");
        lbl.textContent = "💾 已保存";
        state.saveFlashTimer = setTimeout(function () {
          state.saveFlashTimer = null;
          updateSaveButtonUI();
        }, 1800);
      }
    } catch (err) {
      showToast("保存修改失败：" + (err && err.message ? err.message : String(err)), "error");
    } finally {
      state.projectSaving = false;
      updateSaveButtonUI();
    }
  }

  function populateGlobalParamInputs() {
    var p = Object.assign({}, state.bundle.params, state.scenario.global_params || {});
    $("gp-start-hgl").value = p.start_hgl_m;
    $("gp-ch").value = p.ch;
    $("gp-cover").value = p.cover_m;
    $("gp-kh").value = p.kh;
    $("gp-pthresh").value = p.pressure_threshold_m;
    $("gp-local-coeff").value = p.local_coeff;
  }

  // =========================================================================
  // 5. 核心重算管线（<10ms 实时联动全网 + 归因 + 纵断面 + 水锤 + 3D刷新）
  // =========================================================================
  function recomputeAll(autoSpotlightCheck) {
    var b = state.bundle;
    var scen = state.scenario;

    try {
      state.hydDyn = Solver.solveHydraulics(b, scen, "dynamic", state.mode);
      state.hydSta = Solver.solveHydraulics(b, scen, "static", state.mode);
      state.hydCurr = state.condition === "dynamic" ? state.hydDyn : state.hydSta;
      state.zones = Solver.computeZones(b, scen, state.hydCurr);
      state.attribution = Solver.computeAttribution(b, scen, state.condition, state.mode);
      state.profile = Solver.computePathProfile(b, state.hydDyn, state.hydSta, state.profileTargetIdx);
      buildProfileSpatialCache();

      // 水锤初筛
      var whSelArr = Array.from(state.whManualPipes);
      var whScopeEff = state.whScope;
      if (whScopeEff === "selected_pipes" && whSelArr.length === 0) {
        whScopeEff = "path_to_node";
      }
      state.whRes = Solver.computeWaterHammerScreening(
        b,
        state.hydDyn,
        whScopeEff,
        whSelArr,
        state.profileTargetIdx,
        state.whParams
      );
      state.whMapByPi = Object.create(null);
      // 全网水锤着色使用全网初筛缓存
      var whAll = whScopeEff === "whole_network"
        ? state.whRes
        : Solver.computeWaterHammerScreening(b, state.hydDyn, "whole_network", null, null, state.whParams);
      for (var wi = 0; wi < whAll.pipes.length; wi++) {
        state.whMapByPi[whAll.pipes[wi].pi] = whAll.pipes[wi];
      }

      // 若有改动，自动关闭灵敏度模式（v1.4：不再自动切入改动影响聚光灯，保留用户当前着色视图）
      var gCnt = state.attribution.group_count;
      if (gCnt > 0) {
        if (state.sensitivityRes) {
          state.sensitivityRes = null;
          $("sensitivity-banner").classList.add("hidden");
        }
      } else {
        state.spotlightOn = false;
        if (state.sensitivityRes) {
          state.sensitivityRes = Solver.computeNodeSensitivity(b, state.hydCurr, state.sensitivityRes.source_node_idx);
        }
      }
      state.prevGroupCount = gCnt;

      // 更新顶部与悬浮状态
      updateKpiStrip();
      updateSpotlightControls();
      updateLegend();
      populateLeafSelector();
      updateAll3DVisuals();
      renderProfileCanvas();
      renderAttributionTab();
      renderEditorTab();
      renderZonesTab();
      renderWaterHammerTab();
      refreshWhActiveSegmentAfterRecompute();
      updateSaveButtonUI();

      if (state.hydCurr.warnings && state.hydCurr.warnings.length > 0) {
        showToast("提示：" + state.hydCurr.warnings[0], "warn");
      }
    } catch (err) {
      console.error(err);
      showToast("水力计算错误：" + err.message, "error");
    }
  }

  function updateKpiStrip() {
    var s = state.hydCurr.summary;
    $("kpi-fh-range").textContent = s.min_fh.toFixed(1) + " ~ " + s.max_fh.toFixed(1) + " m";
    var elU = $("kpi-under");
    elU.textContent = s.underpressure_hh + "户 (" + s.underpressure_nodes + "点)";
    elU.style.color = s.underpressure_hh > 0 ? "#38bdf8" : "#6ee7b7";

    var elO = $("kpi-over");
    elO.textContent = s.overpressure_hh + "户 (" + s.overpressure_nodes + "点)";
    elO.style.color = s.overpressure_hh > 0 ? "#fca5a5" : "#6ee7b7";

    $("kpi-leaf").textContent = s.leaf_ok_count + " / " + s.leaf_high_count + " / " + s.leaf_low_count;
    $("kpi-q-prv").textContent = s.peak_q_ls.toFixed(2) + " L/s · " + s.prv_active_count + "阀";

    $("change-count-pill").textContent = String(state.attribution.group_count);
    $("active-edits-cnt").textContent = state.attribution.group_count + " 项";
  }

  function updateSpotlightControls() {
    var gCnt = state.attribution ? state.attribution.group_count : 0;
    var tag = $("spotlight-tag");
    var isSpot = state.spotlightOn && gCnt > 0;
    document.querySelectorAll("#color-mode-seg .seg-btn").forEach(function (btn) {
      var cm = btn.dataset.cmode;
      btn.classList.toggle("active", cm === (isSpot ? "spotlight" : "full"));
      if (cm === "spotlight") {
        btn.title = gCnt > 0
          ? "突出显示受改动影响管路，未受影响段退灰"
          : "当前无改动，调整参数后即可开启改动影响聚光灯";
      }
    });
    if (gCnt === 0) {
      tag.textContent = "全管路水压着色";
      tag.className = "mini-tag tag-ok";
    } else if (isSpot) {
      tag.textContent = gCnt + "项改动 · 聚光中";
      tag.className = "mini-tag tag-warn";
    } else {
      tag.textContent = gCnt + "项改动 · 全管水压色";
      tag.className = "mini-tag tag-info";
    }
  }

  function applyFhColorChange(idx, newHex, syncEditor) {
    if (idx < 0 || idx >= FH_STOPS.length) return;
    var hex = normalizeHexColor(newHex, FH_STOPS[idx].color);
    FH_STOPS[idx].color = hex;
    saveFhColors();

    // 同步图例行与展开编辑区中的颜色选择器，避免重复重建 DOM 导致拖拽选色中断
    var swInp = document.querySelector('#legend-items input.legend-swatch-picker[data-fh-idx="' + idx + '"]');
    if (swInp && swInp.value.toUpperCase() !== hex) swInp.value = hex;
    if (syncEditor !== false) {
      var edInp = document.querySelector('#legend-palette-grid input.legend-swatch-picker[data-fh-idx="' + idx + '"]');
      if (edInp && edInp.value.toUpperCase() !== hex) edInp.value = hex;
    }
    var gradBar = $("legend-grad-bar");
    if (gradBar) {
      gradBar.style.background = buildFhGradientCss();
    }

    // 毫秒级实时刷新 3D/2D 管段、节点与纵断面管心线着色
    if (gfx.scene && state.hydCurr) {
      updatePipes3D();
      updateNodes3D();
    }
    if (state.profile) {
      renderProfileCanvas();
    }
  }

  function applyFhPresetColors(hexList, toastMsg) {
    for (var i = 0; i < FH_STOPS.length && i < hexList.length; i++) {
      FH_STOPS[i].color = normalizeHexColor(hexList[i], DEFAULT_FH_STOPS[i].color);
    }
    saveFhColors();
    renderFhPaletteEditor();
    updateLegend();
    if (gfx.scene && state.hydCurr) {
      updatePipes3D();
      updateNodes3D();
    }
    if (state.profile) {
      renderProfileCanvas();
    }
    if (toastMsg) showToast(toastMsg, "success");
  }

  function renderFhPaletteEditor() {
    var grid = $("legend-palette-grid");
    if (!grid) return;
    grid.innerHTML = FH_STOPS.map(function (st, idx) {
      return '<div class="palette-item">' +
        '<label title="点击自定义 ' + escHtml(st.label) + ' 的颜色">' +
        '<input type="color" class="legend-swatch-picker" data-fh-idx="' + idx + '" value="' + escHtml(st.color) + '" />' +
        '<span>' + escHtml(st.label) + '</span>' +
        '</label>' +
        '</div>';
    }).join("");
  }

  function updateLegend() {
    var titleEl = $("legend-title");
    var itemsEl = $("legend-items");
    var btnPal = $("btn-legend-palette");
    var edPanel = $("legend-palette-editor");
    var rows = [];
    var isFhMode = false;

    if (state.sensitivityRes) {
      titleEl.textContent = "解析灵敏度热力图 (∂h/∂户)";
      rows = [
        { color: "#dc2626", text: "高敏感（大幅降压）" },
        { color: "#f97316", text: "中等敏感" },
        { color: "#fde047", text: "轻微敏感" },
        { color: "#475569", text: "减压阀截断/无影响" }
      ];
    } else if (state.spotlightOn && state.attribution && state.attribution.group_count > 0) {
      titleEl.textContent = "改动影响 Δfh (m) — 红升蓝降";
      rows = [
        { color: "#dc2626", text: "直接升压 (Δfh>+0.05m)" },
        { color: "#2563eb", text: "直接降压 (Δfh<-0.05m)" },
        { color: "#f97316", text: "干管耦合间接支管(虚线)", dashed: true },
        { color: "#fbbf24", text: "改动源信标柱" },
        { color: "rgba(148,163,184,0.35)", text: "未受影响段(|Δfh|<0.05m)" }
      ];
    } else if (state.colorMetric === "fh") {
      isFhMode = true;
      titleEl.textContent = (state.condition === "dynamic" ? "动水压" : "静水压") +
        (state.fhGradientMode ? " · 自由水头渐变 (m)" : " · 自由水头 (m)");
      rows = FH_STOPS.map(function (st, idx) { return { color: st.color, text: st.label, fhIdx: idx }; });
    } else if (state.colorMetric === "hgl") {
      titleEl.textContent = "水压标高 HGL (m)";
      rows = [
        { color: "#ef4444", text: "高水压标高（近起点）" },
        { color: "#facc15", text: "中段水压标高" },
        { color: "#38bdf8", text: "低水压标高（末端/减压后）" }
      ];
    } else if (state.colorMetric === "vel") {
      titleEl.textContent = "管段流速 (m/s)";
      rows = [
        { color: "#64748b", text: "0 无流量" },
        { color: "#38bdf8", text: "<0.3 偏低" },
        { color: "#22c55e", text: "0.3~0.8 经济" },
        { color: "#f59e0b", text: "0.8~1.2 偏高" },
        { color: "#ef4444", text: ">1.2 过高" }
      ];
    } else if (state.colorMetric === "de") {
      titleEl.textContent = "管段公称外径 De (mm)";
      rows = [
        { color: "#60a5fa", text: "De32~40" },
        { color: "#34d399", text: "De50~63" },
        { color: "#facc15", text: "De75~90" },
        { color: "#fb923c", text: "De110~125" },
        { color: "#f43f5e", text: ">=De140" }
      ];
    } else if (state.colorMetric === "sdr") {
      titleEl.textContent = "承压等级 (SDR / PN)";
      rows = [
        { color: "#ef4444", text: "SDR11 (1.6MPa)" },
        { color: "#f97316", text: "SDR13.6 (1.25MPa)" },
        { color: "#38bdf8", text: "SDR17 (1.0MPa)" },
        { color: "#22c55e", text: "SDR21 (0.8MPa)" },
        { color: "#a78bfa", text: "SDR26 (0.6MPa)" }
      ];
    } else if (state.colorMetric === "wh") {
      titleEl.textContent = "水锤初筛风险等级";
      rows = [
        { color: "#ef4444", text: "高风险（超PN或气化）" },
        { color: "#f59e0b", text: "中风险（逼近PN/负压）" },
        { color: "#22c55e", text: "低风险" }
      ];
    }

    if (btnPal) {
      btnPal.classList.toggle("hidden", !isFhMode);
      if (!isFhMode && edPanel) {
        edPanel.classList.add("hidden");
        btnPal.classList.remove("active");
      }
    }

    if (isFhMode && state.fhGradientMode) {
      itemsEl.innerHTML =
        '<div class="legend-grad-wrap">' +
          '<div class="legend-grad-neg">' +
            '<input type="color" class="legend-swatch-picker" data-fh-idx="0" value="' + escHtml(FH_STOPS[0].color) + '" title="点击自定义负压告警色" />' +
            '<span>&lt;0m</span>' +
          '</div>' +
          '<div class="legend-grad-bar-box">' +
            '<div class="legend-grad-bar" id="legend-grad-bar" style="background:' + buildFhGradientCss() + '"></div>' +
            '<div class="legend-grad-ticks"><span>0m</span><span>16m</span><span>40m</span><span>70m</span><span>100m+</span></div>' +
          '</div>' +
        '</div>';
      return;
    }

    itemsEl.innerHTML = rows.map(function (r) {
      if (isFhMode && r.fhIdx !== undefined) {
        return '<div class="legend-item">' +
          '<input type="color" class="legend-swatch-picker" data-fh-idx="' + r.fhIdx + '" value="' + escHtml(r.color) + '" title="点击自定义颜色" />' +
          '<span>' + escHtml(r.text) + '</span>' +
          '</div>';
      }
      var swClass = r.dashed ? "legend-swatch dashed" : "legend-swatch";
      var swStyle = r.dashed ? "" : (' style="background:' + r.color + '"');
      return '<div class="legend-item"><span class="' + swClass + '"' + swStyle + '></span><span>' + escHtml(r.text) + '</span></div>';
    }).join("");
  }

  // =========================================================================
  // 6. Three.js 3D/2D 场景构建与增量更新
  // =========================================================================
  function initThreeScene() {
    var container = $("viewport-3d");
    gfx.container = container;
    var w = container.clientWidth || 800;
    var h = container.clientHeight || 500;

    gfx.renderer = new THREE.WebGLRenderer({ antialias: true, alpha: false, powerPreference: "high-performance" });
    gfx.renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    gfx.renderer.setSize(w, h);
    gfx.renderer.setClearColor(0x0b111b, 1);
    container.appendChild(gfx.renderer.domElement);

    gfx.scene = new THREE.Scene();

    // 灯光（专业工程三点照明）
    var amb = new THREE.AmbientLight(0xdbeafe, 0.72);
    gfx.scene.add(amb);
    var dir1 = new THREE.DirectionalLight(0xffffff, 0.72);
    dir1.position.set(1400, 2600, 1200);
    gfx.scene.add(dir1);
    var dir2 = new THREE.DirectionalLight(0x93c5fd, 0.35);
    dir2.position.set(-1500, 1200, -1400);
    gfx.scene.add(dir2);

    // 双相机（3D 透视 + 2D 正交平面）
    gfx.perspCam = new THREE.PerspectiveCamera(44, w / h, 2, 40000);
    var frustum = 2100;
    var asp = w / h;
    gfx.orthoCam = new THREE.OrthographicCamera(-frustum * asp, frustum * asp, frustum, -frustum, 1, 40000);
    gfx.camera = gfx.perspCam;

    gfx.controls = new THREE.OrbitControls(gfx.camera, gfx.renderer.domElement);
    gfx.controls.enableDamping = true;
    gfx.controls.dampingFactor = 0.08;
    gfx.controls.maxDistance = 16000;
    gfx.controls.minDistance = 20;
    gfx.controls.screenSpacePanning = true;
    gfx.controls.addEventListener("change", function () {
      gfx.needsLabelUpdate = true;
      gfx.needsNodeScaleUpdate = true;
      updateCompassUI();
      updateProfileCursorTags();
    });

    gfx.raycaster = new THREE.Raycaster();
    gfx.mouseNdc = new THREE.Vector2();
    gfx.clock = new THREE.Clock();

    buildProjectSceneObjects();
    initProfile3DCursors();
    applyCameraMouseBindings();

    // 鼠标拾取、3D 节点右键快捷菜单、2D 右键平面旋转与悬停事件
    var dom = gfx.renderer.domElement;
    dom.addEventListener("contextmenu", function (ev) {
      ev.preventDefault();
      var dist = Math.hypot(ev.clientX - gfx.rightDownPos.x, ev.clientY - gfx.rightDownPos.y);
      if (dist <= 5) {
        var nodeIdx = raycastNodeOnly(ev);
        if (nodeIdx !== null) {
          openNodeContextMenu(nodeIdx, ev.clientX, ev.clientY);
          return;
        }
      }
      closeNodeContextMenu();
    });
    dom.addEventListener("wheel", function () {
      closeNodeContextMenu();
    }, { passive: true });
    dom.addEventListener("pointerdown", function (ev) {
      closeNodeContextMenu();
      gfx.isPointerDown = true;
      gfx.pointerDownButton = ev.button;
      gfx.pointerDownPos.x = ev.clientX;
      gfx.pointerDownPos.y = ev.clientY;
      if (ev.button === 2) {
        gfx.rightDownPos.x = ev.clientX;
        gfx.rightDownPos.y = ev.clientY;
      }
      if (state.viewMode === "2d" && ev.button === 2) {
        gfx.is2DRotating = true;
        gfx.rot2dStartX = ev.clientX;
        gfx.rot2dStartYaw = state.yaw2dDeg;
        ev.preventDefault();
      }
    });
    window.addEventListener("pointerdown", function (ev) {
      var menu = $("node-context-menu");
      if (menu && !menu.classList.contains("hidden") && !ev.target.closest("#node-context-menu")) {
        closeNodeContextMenu();
      }
    });
    window.addEventListener("pointermove", function (ev) {
      if (gfx.is2DRotating && state.viewMode === "2d") {
        var dx = ev.clientX - gfx.rot2dStartX;
        apply2DRotation(gfx.rot2dStartYaw + dx * 0.45);
      }
    });
    window.addEventListener("pointerup", function () {
      if (gfx.is2DRotating) {
        gfx.is2DRotating = false;
      }
    });
    dom.addEventListener("pointerup", function (ev) {
      if (!gfx.isPointerDown) return;
      var btn = gfx.pointerDownButton;
      gfx.isPointerDown = false;
      var dx = ev.clientX - gfx.pointerDownPos.x;
      var dy = ev.clientY - gfx.pointerDownPos.y;
      if (btn === 0 && Math.hypot(dx, dy) < 6) {
        handleViewportClick(ev);
      }
    });
    dom.addEventListener("pointermove", handleViewportHover);
    dom.addEventListener("pointerleave", function () {
      $("hover-tooltip").classList.add("hidden");
    });

    // 井号标签事件委托：点名字直接秒选节点，悬停即时弹出 Tooltip
    var labelsLayer = $("labels-layer");
    if (labelsLayer) {
      labelsLayer.addEventListener("click", function (ev) {
        var tag = ev.target.closest(".node-label-tag[data-node-idx]");
        if (!tag) return;
        ev.stopPropagation();
        closeNodeContextMenu();
        var nIdx = Number(tag.dataset.nodeIdx);
        if (Number.isFinite(nIdx)) {
          selectNode(nIdx, false);
        }
      });
      labelsLayer.addEventListener("contextmenu", function (ev) {
        var tag = ev.target.closest(".node-label-tag[data-node-idx]");
        if (!tag) return;
        ev.preventDefault();
        ev.stopPropagation();
        var nIdx = Number(tag.dataset.nodeIdx);
        if (Number.isFinite(nIdx)) {
          openNodeContextMenu(nIdx, ev.clientX, ev.clientY);
        }
      });
      labelsLayer.addEventListener("mousemove", function (ev) {
        var tag = ev.target.closest(".node-label-tag[data-node-idx]");
        if (!tag) return;
        var nIdx = Number(tag.dataset.nodeIdx);
        if (Number.isFinite(nIdx)) {
          showNodeTooltip(nIdx, ev);
        }
      });
      labelsLayer.addEventListener("mouseout", function (ev) {
        var tag = ev.target.closest(".node-label-tag[data-node-idx]");
        if (tag) $("hover-tooltip").classList.add("hidden");
      });
    }

    // 全局 Ctrl+S / Cmd+S 保存修改至工程源文件；Q / E 控制 2D 平面自由旋转；Esc 关闭右键菜单
    window.addEventListener("keydown", function (ev) {
      if ((ev.ctrlKey || ev.metaKey) && (ev.key === "s" || ev.key === "S")) {
        ev.preventDefault();
        saveProjectStateToSource();
        return;
      }
      if (ev.key === "Escape") {
        closeNodeContextMenu();
        return;
      }
      var activeTag = document.activeElement ? document.activeElement.tagName : "";
      if (activeTag === "INPUT" || activeTag === "TEXTAREA" || activeTag === "SELECT") return;
      if (state.viewMode === "2d") {
        var k = (ev.key || "").toLowerCase();
        var step = ev.shiftKey ? 5 : 15;
        if (k === "q") {
          apply2DRotation(state.yaw2dDeg - step);
        } else if (k === "e") {
          apply2DRotation(state.yaw2dDeg + step);
        }
      }
    });

    window.addEventListener("resize", handleResize);
  }

  function buildProjectSceneObjects() {
    buildTerrainTin();
    buildReferenceGrid();
    buildPipesInstanced();
    buildNodes3D();
    buildSpatialHazards3D();

    gfx.prvRingGroup = new THREE.Group();
    gfx.beaconGroup = new THREE.Group();
    gfx.curtainGroup = new THREE.Group();
    gfx.customZoneGroup = new THREE.Group();
    gfx.whOverlayGroup = new THREE.Group();
    gfx.scene.add(gfx.prvRingGroup);
    gfx.scene.add(gfx.beaconGroup);
    gfx.scene.add(gfx.curtainGroup);
    gfx.scene.add(gfx.customZoneGroup);
    gfx.scene.add(gfx.whOverlayGroup);

    // 选中节点青色光环
    var selGeo = new THREE.RingGeometry(12, 19, 28);
    selGeo.rotateX(-Math.PI / 2);
    var selMat = new THREE.MeshBasicMaterial({ color: 0x00f5ff, side: THREE.DoubleSide, depthTest: false });
    gfx.selectHighlightMesh = new THREE.Mesh(selGeo, selMat);
    gfx.selectHighlightMesh.renderOrder = 10;
    gfx.scene.add(gfx.selectHighlightMesh);
  }

  function disposeProjectSceneObjects() {
    if (!gfx.scene) return;
    function dropMesh(m) {
      if (!m) return;
      gfx.scene.remove(m);
      if (m.geometry) m.geometry.dispose();
      if (m.material) {
        if (Array.isArray(m.material)) m.material.forEach(function (mt) { mt.dispose(); });
        else m.material.dispose();
      }
    }
    dropMesh(gfx.tinMesh); gfx.tinMesh = null;
    dropMesh(gfx.tinWire); gfx.tinWire = null;
    if (gfx.tinGeom) { gfx.tinGeom.dispose(); gfx.tinGeom = null; }
    gfx.tinBaseVerts = null;
    gfx.tinBasemapMode = false;
    disposeBasemapSceneObjects();

    if (gfx.refGridGroup) {
      clearGroup(gfx.refGridGroup);
      gfx.scene.remove(gfx.refGridGroup);
      gfx.refGridGroup = null;
    }

    dropMesh(gfx.activePipeMesh); gfx.activePipeMesh = null;
    dropMesh(gfx.dimmedPipeMesh); gfx.dimmedPipeMesh = null;
    gfx.activePipeColorReady = false;
    gfx.segMeta = [];

    [
      "indirectDashGroup", "nodeGroup", "prvRingGroup",
      "hazardGroup", "beaconGroup", "curtainGroup", "customZoneGroup", "whOverlayGroup"
    ].forEach(function (gKey) {
      if (gfx[gKey]) {
        clearGroup(gfx[gKey]);
        gfx.scene.remove(gfx[gKey]);
        gfx[gKey] = null;
      }
    });
    gfx.nodeMeshes = [];
    gfx.prvRingEntries = [];
    gfx.hazardMeshes = [];

    dropMesh(gfx.selectHighlightMesh);
    gfx.selectHighlightMesh = null;
  }

  function reloadProjectBundle(newBundle) {
    closeNodeContextMenu();
    disposeProjectSceneObjects();

    // 重置方案与交互状态
    state.scenario = {
      global_params: {},
      pipe_overrides: {},
      node_prvs: {},
      node_hh_overrides: {},
      zone_names: {},
      custom_zones: []
    };
    state.highlightedZoneIds.clear();
    state.whManualPipes.clear();
    state.whBatchScreening = null;
    state.whBatchLoadedOnce = false;
    state.whBatchLoading = false;
    state.whBatchCloseTimeS = 3.0;
    state.whNetMinTimeLoading = false;
    state.whNetMinTimeRes = null;
    state.whNetMinTimeMap = Object.create(null);
    state.whSegMinTimeLoading = false;
    state.whSegMinTimeRes = null;
    state.whMocRes = null;
    state.whFocus3D = false;
    state.whUpValveIdx = null;
    state.whDownValveIdx = null;
    state.whActiveSeg = null;
    gfx.whTagPositions = { valve: null, max: null, min: null };
    if ($("wh-batch-ts-input")) $("wh-batch-ts-input").value = "3.0";
    if ($("wh-net-mintime-box")) { $("wh-net-mintime-box").innerHTML = ""; $("wh-net-mintime-box").classList.add("hidden"); }
    if ($("wh-seg-mintime-box")) { $("wh-seg-mintime-box").innerHTML = ""; $("wh-seg-mintime-box").classList.add("hidden"); }
    if ($("wh-moc-rated-source")) { $("wh-moc-rated-source").textContent = ""; $("wh-moc-rated-source").classList.add("hidden"); }
    if ($("wh-focus-banner")) $("wh-focus-banner").classList.add("hidden");
    if ($("bview-wh-dot")) $("bview-wh-dot").classList.add("hidden");
    updateWh3DTags();
    state.sensitivityRes = null;
    state.spotlightOn = false;
    state.prevGroupCount = 0;
    state.yaw2dDeg = 0;
    state.profHoverSample = null;
    state.profLockSample = null;
    updateProfile3DCursor("hover", null);
    updateProfile3DCursor("lock", null);
    if ($("sensitivity-banner")) $("sensitivity-banner").classList.add("hidden");
    if ($("labels-layer")) $("labels-layer").innerHTML = "";

    setupBundle(newBundle);
    state.mode = "check";
    state.condition = "dynamic";
    var restoreInfo = restoreSavedScenarioFromBundle(newBundle);
    syncConditionModeButtons();
    configureRunModeUI();
    buildProjectSceneObjects();
    recomputeAll(restoreInfo.restored);
    updateSaveButtonUI();
    resetCameraView(false);
    updateCompassUI();

    if (restoreInfo.restored) {
      showToast(
        "已自动恢复上次保存的修改（共 " + restoreInfo.changeCount + " 项改动" +
          (restoreInfo.savedAt ? (" · 保存于 " + restoreInfo.savedAt) : "") + "）",
        "success"
      );
    }

    // 切换项目后自动重置并重新查询该项目的卫星底图缓存
    resetProjectBasemapState();
    if (BACKEND_AVAILABLE) {
      loadBasemapStatus(true);
    }
  }

  function buildTerrainTin() {
    var tin = (state.bundle.terrain && state.bundle.terrain.tin) || { vertices_local: [], indices: [] };
    var verts = tin.vertices_local || [];
    var indices = tin.indices || [];
    gfx.tinBaseVerts = verts;

    var er = (state.bundle.meta && state.bundle.meta.elev_range) || {};
    var zMin = (er.tin_z_min !== undefined ? er.tin_z_min : (er.node_z_min !== undefined ? er.node_z_min : state.origin.z)) - state.origin.z;
    var zMax = (er.tin_z_max !== undefined ? er.tin_z_max : (er.node_z_max !== undefined ? er.node_z_max : state.origin.z + 50)) - state.origin.z;
    var zSpan = Math.max(1.0, zMax - zMin);

    var minX = Infinity, maxX = -Infinity, minZ = Infinity, maxZ = -Infinity;
    var minLz = Infinity, maxLz = -Infinity;

    if (verts.length > 0 && indices.length >= 3) {
      var posArr = new Float32Array(verts.length * 3);
      var colArr = new Float32Array(verts.length * 3);
      var cTmp = new THREE.Color();

      for (var i = 0; i < verts.length; i++) {
        var lx = verts[i][0], ly = verts[i][1], lz = verts[i][2];
        var tx = lx, ty = lz * state.zExag, tz = -ly;
        posArr[i * 3] = tx;
        posArr[i * 3 + 1] = ty;
        posArr[i * 3 + 2] = tz;
        if (tx < minX) minX = tx;
        if (tx > maxX) maxX = tx;
        if (tz < minZ) minZ = tz;
        if (tz > maxZ) maxZ = tz;
        if (lz < minLz) minLz = lz;
        if (lz > maxLz) maxLz = lz;

        // 低饱和度工程地形配色（防与水力高饱和红黄蓝撞色）
        var t = Math.max(0, Math.min(1, (lz - zMin) / zSpan));
        if (t < 0.35) {
          cTmp.set(lerpHex("#1c2b2d", "#293b39", t / 0.35));
        } else if (t < 0.7) {
          cTmp.set(lerpHex("#293b39", "#3b4642", (t - 0.35) / 0.35));
        } else {
          cTmp.set(lerpHex("#3b4642", "#545247", (t - 0.7) / 0.3));
        }
        colArr[i * 3] = cTmp.r;
        colArr[i * 3 + 1] = cTmp.g;
        colArr[i * 3 + 2] = cTmp.b;
      }

      var geom = new THREE.BufferGeometry();
      geom.setAttribute("position", new THREE.BufferAttribute(posArr, 3));
      geom.setAttribute("color", new THREE.BufferAttribute(colArr, 3));
      geom.setAttribute("uv", new THREE.BufferAttribute(new Float32Array(verts.length * 2), 2));
      geom.setIndex(indices);
      geom.computeVertexNormals();
      gfx.tinGeom = geom;
      gfx.tinBasemapMode = false;

      var mat = new THREE.MeshLambertMaterial({
        vertexColors: true,
        side: THREE.DoubleSide,
        transparent: state.layers.tinAlpha,
        opacity: state.layers.tinAlpha ? 0.45 : 1.0,
        depthWrite: !state.layers.tinAlpha,
        polygonOffset: true,
        polygonOffsetFactor: 2,
        polygonOffsetUnits: 2
      });
      gfx.tinMesh = new THREE.Mesh(geom, mat);
      gfx.tinMesh.renderOrder = 0;
      gfx.scene.add(gfx.tinMesh);

      var wireMat = new THREE.MeshBasicMaterial({
        color: 0x475569,
        wireframe: true,
        transparent: true,
        opacity: 0.22,
        depthWrite: false
      });
      gfx.tinWire = new THREE.Mesh(geom, wireMat);
      gfx.tinWire.visible = state.layers.wire;
      gfx.scene.add(gfx.tinWire);
    } else {
      // 无 TIN 地形时退化使用节点包络范围（兼容仅上传 network_model.json 的导入项目）
      var nodes = state.bundle.nodes || [];
      for (var ni = 0; ni < nodes.length; ni++) {
        var lg = nodes[ni].local_ground || [0, 0, 0];
        var nx = lg[0], nz = -lg[1], nlz = lg[2];
        if (nx < minX) minX = nx;
        if (nx > maxX) maxX = nx;
        if (nz < minZ) minZ = nz;
        if (nz > maxZ) maxZ = nz;
        if (nlz < minLz) minLz = nlz;
        if (nlz > maxLz) maxLz = nlz;
      }
      gfx.tinGeom = null;
      gfx.tinMesh = null;
      gfx.tinWire = null;
    }

    if (!Number.isFinite(minX)) { minX = -500; maxX = 500; minZ = -500; maxZ = 500; minLz = -10; maxLz = 10; }
    gfx.tinBounds = { minX: minX, maxX: maxX, minZ: minZ, maxZ: maxZ, zMin: minLz, zMax: maxLz };
    gfx.boundCenter = new THREE.Vector3((minX + maxX) * 0.5, ((minLz + maxLz) * 0.5) * state.zExag, (minZ + maxZ) * 0.5);
    gfx.boundRadius = Math.max(300, Math.max(maxX - minX, maxZ - minZ) * 0.6);
  }

  function makeAxisSprite(text, colorHex) {
    var cv = document.createElement("canvas");
    cv.width = 160;
    cv.height = 64;
    var ctx = cv.getContext("2d");
    ctx.clearRect(0, 0, cv.width, cv.height);
    ctx.fillStyle = "rgba(11, 17, 27, 0.82)";
    ctx.strokeStyle = colorHex;
    ctx.lineWidth = 3;
    ctx.beginPath();
    ctx.roundRect ? ctx.roundRect(6, 6, 148, 52, 10) : ctx.rect(6, 6, 148, 52);
    ctx.fill();
    ctx.stroke();
    ctx.fillStyle = colorHex;
    ctx.font = "bold 28px 'Microsoft YaHei', Consolas, sans-serif";
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.fillText(text, 80, 33);

    var tex = new THREE.CanvasTexture(cv);
    tex.minFilter = THREE.LinearFilter;
    var mat = new THREE.SpriteMaterial({ map: tex, transparent: true, depthWrite: false });
    var sp = new THREE.Sprite(mat);
    sp.scale.set(170, 68, 1);
    sp.renderOrder = 1;
    return sp;
  }

  function buildReferenceGrid() {
    var b = gfx.tinBounds || { minX: -1000, maxX: 1000, minZ: -1000, maxZ: 1000, zMin: -20, zMax: 20 };
    var pad = 500;
    var x0 = Math.floor((b.minX - pad) / 500) * 500;
    var x1 = Math.ceil((b.maxX + pad) / 500) * 500;
    var z0 = Math.floor((b.minZ - pad) / 500) * 500;
    var z1 = Math.ceil((b.maxZ + pad) / 500) * 500;

    // 保护极端范围避免顶点数过多
    if (x1 - x0 > 30000) { x0 = b.minX - 500; x1 = b.maxX + 500; }
    if (z1 - z0 > 30000) { z0 = b.minZ - 500; z1 = b.maxZ + 500; }

    var minorStep = 100;
    var majorStep = 500;
    var minorVerts = [];
    var majorVerts = [];

    for (var x = x0; x <= x1 + 0.1; x += minorStep) {
      var isMajorX = Math.abs(Math.round(x / majorStep) * majorStep - x) < 1;
      if (isMajorX) majorVerts.push(x, 0, z0, x, 0, z1);
      else minorVerts.push(x, 0, z0, x, 0, z1);
    }
    for (var z = z0; z <= z1 + 0.1; z += minorStep) {
      var isMajorZ = Math.abs(Math.round(z / majorStep) * majorStep - z) < 1;
      if (isMajorZ) majorVerts.push(x0, 0, z, x1, 0, z);
      else minorVerts.push(x0, 0, z, x1, 0, z);
    }

    gfx.refGridGroup = new THREE.Group();
    gfx.refGridBaseZ = b.zMin - 12.0;

    if (minorVerts.length > 0) {
      var minGeo = new THREE.BufferGeometry();
      minGeo.setAttribute("position", new THREE.Float32BufferAttribute(minorVerts, 3));
      var minMat = new THREE.LineBasicMaterial({
        color: 0x334155,
        transparent: true,
        opacity: 0.28,
        depthWrite: false
      });
      gfx.refGridGroup.add(new THREE.LineSegments(minGeo, minMat));
    }

    if (majorVerts.length > 0) {
      var majGeo = new THREE.BufferGeometry();
      majGeo.setAttribute("position", new THREE.Float32BufferAttribute(majorVerts, 3));
      var majMat = new THREE.LineBasicMaterial({
        color: 0x527499,
        transparent: true,
        opacity: 0.54,
        depthWrite: false
      });
      gfx.refGridGroup.add(new THREE.LineSegments(majGeo, majMat));
    }

    // 东西 / 南北主轴参考线（穿过网格中心）
    var cx = Math.round(((x0 + x1) * 0.5) / 500) * 500;
    var cz = Math.round(((z0 + z1) * 0.5) / 500) * 500;
    var nsGeo = new THREE.BufferGeometry();
    nsGeo.setAttribute("position", new THREE.Float32BufferAttribute([cx, 0.4, z0, cx, 0.4, z1], 3));
    gfx.refGridGroup.add(new THREE.Line(nsGeo, new THREE.LineBasicMaterial({
      color: 0x38bdf8, transparent: true, opacity: 0.62, depthWrite: false
    })));
    var ewGeo = new THREE.BufferGeometry();
    ewGeo.setAttribute("position", new THREE.Float32BufferAttribute([x0, 0.4, cz, x1, 0.4, cz], 3));
    gfx.refGridGroup.add(new THREE.Line(ewGeo, new THREE.LineBasicMaterial({
      color: 0x22d3ee, transparent: true, opacity: 0.52, depthWrite: false
    })));

    // 东南西北方位标牌（Three.js 中 -Z 为正北，+X 为正东）
    var spN = makeAxisSprite("N 正北", "#f87171");
    spN.position.set(cx, 18, z0 - 70);
    gfx.refGridGroup.add(spN);

    var spS = makeAxisSprite("S 正南", "#94a3b8");
    spS.position.set(cx, 18, z1 + 70);
    gfx.refGridGroup.add(spS);

    var spE = makeAxisSprite("E 正东", "#38bdf8");
    spE.position.set(x1 + 85, 18, cz);
    gfx.refGridGroup.add(spE);

    var spW = makeAxisSprite("W 正西", "#94a3b8");
    spW.position.set(x0 - 85, 18, cz);
    gfx.refGridGroup.add(spW);

    gfx.refGridGroup.position.y = gfx.refGridBaseZ * state.zExag;
    gfx.refGridGroup.visible = state.layers.grid;
    gfx.scene.add(gfx.refGridGroup);
  }

  function updateRefGridY() {
    if (!gfx.refGridGroup) return;
    gfx.refGridGroup.position.y = gfx.refGridBaseZ * state.zExag;
    gfx.refGridGroup.visible = state.layers.grid;
  }

  function buildPipesInstanced() {
    var pipes = state.bundle.pipes;
    var segMeta = [];
    for (var i = 0; i < pipes.length; i++) {
      var p = pipes[i];
      var pts = p.local_pipe_pts;
      for (var k = 0; k < pts.length - 1; k++) {
        segMeta.push({
          pi: p.pi,
          p0: pts[k],
          p1: pts[k + 1]
        });
      }
    }
    gfx.segMeta = segMeta;
    var count = Math.max(1, segMeta.length);

    var cylGeo = new THREE.CylinderGeometry(1, 1, 1, 8, 1, false);
    // 使用 MeshBasicMaterial 保证全管路水压色（红/橙/黄/蓝/紫）100% 忠实鲜明，不受暗面光照压黑
    var activeMat = new THREE.MeshBasicMaterial({ color: 0xffffff });
    var dimmedMat = new THREE.MeshBasicMaterial({
      color: 0x64748b,
      transparent: true,
      opacity: 0.22,
      depthWrite: false
    });

    gfx.activePipeMesh = new THREE.InstancedMesh(cylGeo, activeMat, count);
    gfx.activePipeMesh.instanceMatrix.setUsage(THREE.DynamicDrawUsage);
    gfx.activePipeMesh.renderOrder = 3;

    // 关键修复：Three.js r128 必须在首次渲染前预分配 instanceColor 缓冲，确保着色器编译包含 USE_INSTANCING_COLOR
    var initWhite = new THREE.Color(0xffffff);
    for (var ci = 0; ci < count; ci++) {
      gfx.activePipeMesh.setColorAt(ci, initWhite);
    }
    if (gfx.activePipeMesh.instanceColor) {
      gfx.activePipeMesh.instanceColor.needsUpdate = true;
    }
    activeMat.needsUpdate = true;
    gfx.activePipeColorReady = false;

    gfx.dimmedPipeMesh = new THREE.InstancedMesh(cylGeo, dimmedMat, count);
    gfx.dimmedPipeMesh.instanceMatrix.setUsage(THREE.DynamicDrawUsage);
    gfx.dimmedPipeMesh.renderOrder = 1;

    gfx.scene.add(gfx.dimmedPipeMesh);
    gfx.scene.add(gfx.activePipeMesh);

    gfx.indirectDashGroup = new THREE.Group();
    gfx.indirectDashGroup.renderOrder = 4;
    gfx.scene.add(gfx.indirectDashGroup);
  }

  function buildNodes3D() {
    var nodes = state.bundle.nodes;
    var rootIdx = state.bundle.topology.root_idx;
    gfx.nodeGroup = new THREE.Group();
    gfx.nodeMeshes = new Array(nodes.length);

    var geoSphere = new THREE.SphereGeometry(8.0, 14, 12);
    var geoLeaf = new THREE.OctahedronGeometry(9.5, 0);
    var geoValve = new THREE.BoxGeometry(13.5, 13.5, 13.5);
    var geoAir = new THREE.ConeGeometry(9.2, 18.5, 6);
    var geoMud = new THREE.ConeGeometry(9.2, 18.5, 6);
    geoMud.rotateX(Math.PI);
    var geoRoot = new THREE.CylinderGeometry(15, 17, 30, 16);

    for (var i = 0; i < nodes.length; i++) {
      var n = nodes[i];
      var wt = n.well_type || "";
      var geo = geoSphere;
      var role = "normal";
      var outlineHex = 0xf8fafc;
      var outlineScale = 1.24;

      if (i === rootIdx) {
        geo = geoRoot;
        role = "root";
        outlineHex = 0xfde047;
        outlineScale = 1.18;
      } else if (wt.indexOf("排气") !== -1) {
        geo = geoAir;
        role = "air";
        outlineHex = 0x38bdf8;
        outlineScale = 1.22;
      } else if (wt.indexOf("排泥") !== -1) {
        geo = geoMud;
        role = "mud";
        outlineHex = 0xfb923c;
        outlineScale = 1.22;
      } else if (wt.indexOf("阀门") !== -1) {
        geo = geoValve;
        role = "valve";
        outlineHex = 0xffffff;
        outlineScale = 1.20;
      } else if (state.leafNodeSet && state.leafNodeSet.has(i)) {
        geo = geoLeaf;
        role = "leaf";
        outlineHex = 0x67e8f9;
        outlineScale = 1.22;
      }

      var mat = new THREE.MeshBasicMaterial({ color: 0x38bdf8, transparent: false, opacity: 1.0 });
      var mesh = new THREE.Mesh(geo, mat);

      // 高对比度 BackSide 外轮廓描边壳：无论节点与管线是否同色，边缘都锐利清晰、一眼跳出画面
      var outMat = new THREE.MeshBasicMaterial({
        color: outlineHex,
        side: THREE.BackSide,
        transparent: false,
        opacity: 1.0
      });
      var outlineMesh = new THREE.Mesh(geo, outMat);
      outlineMesh.scale.setScalar(outlineScale);
      outlineMesh.renderOrder = 4;
      mesh.add(outlineMesh);

      mesh.userData = {
        kind: "node",
        nodeIdx: i,
        role: role,
        baseOutlineHex: outlineHex,
        outlineMesh: outlineMesh
      };
      mesh.renderOrder = 5;
      gfx.nodeGroup.add(mesh);
      gfx.nodeMeshes[i] = mesh;
    }
    gfx.scene.add(gfx.nodeGroup);
  }

  function buildSpatialHazards3D() {
    gfx.hazardGroup = new THREE.Group();
    gfx.hazardMeshes = [];
    var audit = (state.bundle.terrain && state.bundle.terrain.spatial_audit) || { crests: [], troughs: [] };
    var crestGeo = new THREE.ConeGeometry(11, 24, 4);
    var troughGeo = new THREE.ConeGeometry(11, 24, 4);
    troughGeo.rotateX(Math.PI);

    (audit.crests || []).forEach(function (c, idx) {
      var mat = new THREE.MeshBasicMaterial({ color: 0xf59e0b });
      var m = new THREE.Mesh(crestGeo, mat);
      m.userData = { kind: "hazard", hazardType: "crest", data: c, index: idx };
      m.renderOrder = 6;
      gfx.hazardGroup.add(m);
      gfx.hazardMeshes.push(m);
    });

    (audit.troughs || []).forEach(function (t, idx) {
      var mat = new THREE.MeshBasicMaterial({ color: 0xef4444 });
      var m = new THREE.Mesh(troughGeo, mat);
      m.userData = { kind: "hazard", hazardType: "trough", data: t, index: idx };
      m.renderOrder = 6;
      gfx.hazardGroup.add(m);
      gfx.hazardMeshes.push(m);
    });

    gfx.scene.add(gfx.hazardGroup);
  }

  function updateAll3DVisuals() {
    if (!gfx.scene || !state.hydCurr) return;
    updateTinGeometryY();
    updateRefGridY();
    updatePipes3D();
    updateNodes3D();
    updateHazards3D();
    updateBeacons3D();
    updateHglCurtain3D();
    updateCustomZones3D();
    updateWaterHammer3D();
    if (state.profHoverSample) updateProfile3DCursor("hover", sampleProfileSpatial(state.profHoverSample.station_m));
    if (state.profLockSample) updateProfile3DCursor("lock", sampleProfileSpatial(state.profLockSample.station_m));
    gfx.needsLabelUpdate = true;
  }

  function updateTinGeometryY() {
    if (gfx.tinGeom && gfx.tinBaseVerts && gfx.tinMesh) {
      var pos = gfx.tinGeom.attributes.position.array;
      var verts = gfx.tinBaseVerts;
      var zEx = state.zExag;
      for (var i = 0; i < verts.length; i++) {
        pos[i * 3 + 1] = verts[i][2] * zEx;
      }
      gfx.tinGeom.attributes.position.needsUpdate = true;
      gfx.tinGeom.computeVertexNormals();
    }
    updateBasemapTerrainY(false);
    updateBasemapVisuals();
  }

  function getHighlightedNodeSet() {
    if (state.highlightedZoneIds.size === 0 || !state.zones) return null;
    var set = new Set();
    var allZ = state.zones.topo_branches.concat(state.zones.pressure_zones, state.zones.custom_zones);
    for (var i = 0; i < allZ.length; i++) {
      if (state.highlightedZoneIds.has(allZ[i].zone_id)) {
        var nidxs = allZ[i].node_idxs;
        for (var j = 0; j < nidxs.length; j++) set.add(nidxs[j]);
      }
    }
    return set;
  }

  function updatePipes3D() {
    var segMeta = gfx.segMeta;
    var hyd = state.hydCurr;
    var attr = state.attribution;
    var sens = state.sensitivityRes;
    var zEx = state.zExag;
    var isSpotlight = state.spotlightOn && attr && attr.group_count > 0 && !sens;
    var hlSet = getHighlightedNodeSet();
    var whFocusActive = state.whFocus3D && state.whActiveSeg && state.whActiveSeg.pipe_pis && state.whActiveSeg.pipe_pis.length > 0 && !sens;
    var whPipeSet = null;
    var whPipeEnv = null;
    if (whFocusActive) {
      whPipeSet = new Set(state.whActiveSeg.pipe_pis);
      if (
        state.whMocRes &&
        state.whMocRes.segment &&
        state.whMocRes.segment.up_valve_idx === state.whActiveSeg.up_valve_idx &&
        state.whMocRes.segment.down_valve_idx === state.whActiveSeg.down_valve_idx
      ) {
        whPipeEnv = state.whMocRes.pipe_pressure_envelope || null;
      }
    }

    // 预计算 HGL 范围
    var minHgl = Infinity, maxHgl = -Infinity;
    if (state.colorMetric === "hgl") {
      var nCount = state.bundle.nodes.length;
      for (var ni = 0; ni < nCount; ni++) {
        var hVal = hyd.node_hyd[ni].hgl;
        if (hVal < minHgl) minHgl = hVal;
        if (hVal > maxHgl) maxHgl = hVal;
      }
    }

    // 清理旧间接虚线
    clearGroup(gfx.indirectDashGroup);

    var dummy = new THREE.Object3D();
    var zeroMat = new THREE.Matrix4().makeScale(0, 0, 0);
    var upVec = new THREE.Vector3(0, 1, 0);
    var v0 = new THREE.Vector3();
    var v1 = new THREE.Vector3();
    var dir = new THREE.Vector3();
    var mid = new THREE.Vector3();
    var quat = new THREE.Quaternion();
    var col = new THREE.Color();

    var indirectBuckets = Object.create(null); // hexColor -> [v0, v1, ...]

    for (var i = 0; i < segMeta.length; i++) {
      var sm = segMeta[i];
      var pi = sm.pi;
      var ph = hyd.pipe_hyd[pi];
      var vIdx = ph.v_dir;
      var uIdx = ph.u_dir;

      // 管线视觉微抬高 +2.0m（局部Z），紧贴地形表面略上方彻底避免地形遮埋或洗淡颜色
      v0.set(sm.p0[0], (sm.p0[2] + PIPE_VISUAL_Z_OFFSET) * zEx, -sm.p0[1]);
      v1.set(sm.p1[0], (sm.p1[2] + PIPE_VISUAL_Z_OFFSET) * zEx, -sm.p1[1]);
      dir.subVectors(v1, v0);
      var len = dir.length();
      if (len < 1e-4) {
        gfx.activePipeMesh.setMatrixAt(i, zeroMat);
        gfx.dimmedPipeMesh.setMatrixAt(i, zeroMat);
        continue;
      }

      mid.addVectors(v0, v1).multiplyScalar(0.5);
      quat.setFromUnitVectors(upVec, dir.clone().normalize());
      var rad = pipeVisualRadius(ph.de);
      if (pi === state.selectedPipePi) rad *= 1.35;

      dummy.position.copy(mid);
      dummy.quaternion.copy(quat);
      dummy.scale.set(rad, len, rad);
      dummy.updateMatrix();

      var dimmed = false;
      var isIndirect = false;
      var hex = "#38bdf8";

      if (whFocusActive) {
        if (!whPipeSet.has(pi)) {
          dimmed = true;
        } else {
          rad *= 1.28;
          dummy.scale.set(rad, len, rad);
          dummy.updateMatrix();
          var pEnv = whPipeEnv ? (whPipeEnv[pi] || whPipeEnv[String(pi)]) : null;
          if (pEnv) {
            if (pEnv.exceeds_pn || pEnv.fh_min < -4.0 || pEnv.cavitation_vol_m3 > 0) {
              hex = "#ef4444";
            } else if ((pEnv.pn_head_m > 0 && pEnv.fh_max > 0.85 * pEnv.pn_head_m) || pEnv.fh_min < -2.0) {
              hex = "#f59e0b";
            } else {
              hex = "#10b981";
            }
          } else {
            hex = "#a855f7";
          }
        }
      } else if (hlSet && !hlSet.has(vIdx) && !hlSet.has(uIdx)) {
        dimmed = true;
      } else if (sens) {
        var sn = sens.nodes[vIdx];
        if (sn.blocked_by_prv || Math.abs(sn.dh_dhh_m_per_hh) < 1e-9) {
          dimmed = true;
        } else {
          hex = colorForSensitivity(sn.dh_dhh_m_per_hh, sens.min_dh_dhh_m_per_hh);
        }
      } else if (isSpotlight) {
        var na = attr.node_attribution[vIdx];
        if (Math.abs(na.delta_fh) < 0.05) {
          dimmed = true;
        } else {
          hex = colorForDeltaFh(na.delta_fh);
          if (na.dominant_impact_type === "indirect") {
            isIndirect = true;
          }
        }
      } else {
        if (state.colorMetric === "fh") {
          hex = colorForFh(0.5 * (ph.fh_u + ph.fh_v_in));
        } else if (state.colorMetric === "hgl") {
          hex = colorForHgl(0.5 * (ph.hgl_u + ph.hgl_v_in), minHgl, maxHgl);
        } else if (state.colorMetric === "vel") {
          hex = colorForVel(ph.vel, ph.q_ls);
        } else if (state.colorMetric === "de") {
          hex = colorForDe(ph.de);
        } else if (state.colorMetric === "sdr") {
          hex = colorForSdr(ph.sdr);
        } else if (state.colorMetric === "wh") {
          var whInfo = state.whMapByPi[pi];
          hex = colorForWh(whInfo ? whInfo.risk_level : "低风险");
        }
      }

      if (pi === state.selectedPipePi) {
        dimmed = false;
        hex = "#ffffff";
      }

      if (dimmed) {
        gfx.activePipeMesh.setMatrixAt(i, zeroMat);
        gfx.dimmedPipeMesh.setMatrixAt(i, dummy.matrix);
      } else if (isIndirect) {
        // 间接耦合支管：半透明细管 + 醒目虚线叠加区分！
        gfx.activePipeMesh.setMatrixAt(i, zeroMat);
        gfx.dimmedPipeMesh.setMatrixAt(i, dummy.matrix);
        if (!indirectBuckets[hex]) indirectBuckets[hex] = [];
        indirectBuckets[hex].push(v0.x, v0.y + 2.5, v0.z, v1.x, v1.y + 2.5, v1.z);
      } else {
        gfx.activePipeMesh.setMatrixAt(i, dummy.matrix);
        col.set(hex);
        gfx.activePipeMesh.setColorAt(i, col);
        gfx.dimmedPipeMesh.setMatrixAt(i, zeroMat);
      }
    }

    gfx.activePipeMesh.instanceMatrix.needsUpdate = true;
    if (gfx.activePipeMesh.instanceColor) {
      gfx.activePipeMesh.instanceColor.needsUpdate = true;
      if (!gfx.activePipeColorReady) {
        gfx.activePipeMesh.material.needsUpdate = true;
        gfx.activePipeColorReady = true;
      }
    }
    gfx.dimmedPipeMesh.instanceMatrix.needsUpdate = true;

    // 渲染间接耦合虚线组
    var bucketKeys = Object.keys(indirectBuckets);
    for (var bk = 0; bk < bucketKeys.length; bk++) {
      var bHex = bucketKeys[bk];
      var arr = indirectBuckets[bHex];
      var lGeo = new THREE.BufferGeometry();
      lGeo.setAttribute("position", new THREE.Float32BufferAttribute(arr, 3));
      var lMat = new THREE.LineDashedMaterial({
        color: new THREE.Color(bHex),
        dashSize: 16,
        gapSize: 10,
        linewidth: 2
      });
      var lSegs = new THREE.LineSegments(lGeo, lMat);
      lSegs.computeLineDistances();
      gfx.indirectDashGroup.add(lSegs);
    }
  }

  function computeCameraDistanceToPos(pos) {
    if (state.viewMode === "2d" && gfx.orthoCam) {
      var orthoHalfH = (gfx.orthoCam.top - gfx.orthoCam.bottom) * 0.5 / Math.max(0.05, gfx.orthoCam.zoom);
      return orthoHalfH / Math.tan(THREE.MathUtils.degToRad(22));
    }
    if (gfx.camera) {
      return gfx.camera.position.distanceTo(pos);
    }
    return 1200;
  }

  function computeCamAdaptiveFactor(dist) {
    if (dist >= 1200) {
      return Math.min(2.2, 1.0 + Math.pow((dist - 1200) / 2300, 0.85) * 1.0);
    }
    return 0.65 + 0.35 * Math.max(0, (dist - 250) / 950);
  }

  function updateNodeCameraScales(force) {
    if (!gfx.nodeMeshes || !gfx.nodeMeshes.length || !gfx.camera) return;
    var now = performance.now();
    if (!force && now - gfx.lastNodeScaleUpdateMs < 40) return;
    gfx.lastNodeScaleUpdateMs = now;
    gfx.needsNodeScaleUpdate = false;

    var userScale = state.nodeScale || 1.0;
    var is2D = state.viewMode === "2d" && gfx.orthoCam;
    var sharedFactor2D = is2D ? computeCamAdaptiveFactor(computeCameraDistanceToPos(gfx.nodeMeshes[0].position)) : null;

    for (var i = 0; i < gfx.nodeMeshes.length; i++) {
      var mesh = gfx.nodeMeshes[i];
      if (!mesh) continue;
      var camFactor = is2D ? sharedFactor2D : computeCamAdaptiveFactor(gfx.camera.position.distanceTo(mesh.position));
      var selMul = (i === state.selectedNodeIdx) ? 1.45 : 1.0;
      mesh.scale.setScalar(userScale * camFactor * selMul);

      if (i === state.selectedNodeIdx && gfx.selectHighlightMesh) {
        var selScale = userScale * camFactor * 1.15;
        gfx.selectHighlightMesh.position.set(mesh.position.x, mesh.position.y + 4 * selScale, mesh.position.z);
        gfx.selectHighlightMesh.scale.setScalar(selScale);
        gfx.selectHighlightMesh.visible = true;
      }
    }

    if (gfx.prvRingEntries && gfx.prvRingEntries.length) {
      for (var r = 0; r < gfx.prvRingEntries.length; r++) {
        var ent = gfx.prvRingEntries[r];
        var nm = gfx.nodeMeshes[ent.nodeIdx];
        if (!nm) continue;
        var rFactor = is2D ? sharedFactor2D : computeCamAdaptiveFactor(gfx.camera.position.distanceTo(nm.position));
        var rScale = userScale * rFactor;
        ent.mesh.position.set(nm.position.x, nm.position.y + 8 * rScale, nm.position.z);
        ent.mesh.scale.setScalar(rScale);
      }
    }
  }

  function updateNodes3D() {
    var nodes = state.bundle.nodes;
    var hyd = state.hydCurr;
    var attr = state.attribution;
    var sens = state.sensitivityRes;
    var zEx = state.zExag;
    var oZ = state.origin.z;
    var isSpotlight = state.spotlightOn && attr && attr.group_count > 0 && !sens;
    var hlSet = getHighlightedNodeSet();
    var whFocusActive = state.whFocus3D && state.whActiveSeg && state.whActiveSeg.node_idxs && state.whActiveSeg.node_idxs.length > 0 && !sens;
    var whNodeSet = whFocusActive ? new Set(state.whActiveSeg.node_idxs) : null;

    gfx.nodeGroup.visible = state.layers.nodes;
    clearGroup(gfx.prvRingGroup);
    gfx.prvRingEntries = [];
    gfx.prvRingGroup.visible = state.layers.nodes;

    var ringGeo = new THREE.TorusGeometry(13, 2.5, 8, 22);
    ringGeo.rotateX(Math.PI / 2);

    if (gfx.selectHighlightMesh && state.selectedNodeIdx === null) {
      gfx.selectHighlightMesh.visible = false;
    }

    for (var i = 0; i < nodes.length; i++) {
      var n = nodes[i];
      var nh = hyd.node_hyd[i];
      var mesh = gfx.nodeMeshes[i];

      // 抬高节点并按所连最大管径动态确保节点露头于粗管上方，彻底杜绝被管段吞没
      var maxDe = 63;
      var connPis = state.nodeConnectedPipes[i] || [];
      for (var c = 0; c < connPis.length; c++) {
        var cPh = hyd.pipe_hyd[connPis[c]];
        if (cPh && cPh.de > maxDe) maxDe = cPh.de;
      }
      var pipeRad = pipeVisualRadius(maxDe);
      var baseY = (n.local_ground[2] + NODE_VISUAL_Z_OFFSET) * zEx;
      var pipeCenterY = ((nh.pipe_elev - oZ) + PIPE_VISUAL_Z_OFFSET) * zEx;
      var finalY = Math.max(baseY, pipeCenterY + pipeRad * 0.72 + 4.0);
      var pos = new THREE.Vector3(n.local_ground[0], finalY, -n.local_ground[1]);
      mesh.position.copy(pos);

      var dimmed = false;
      var hex = "#38bdf8";
      if (whFocusActive) {
        if (!whNodeSet.has(i)) {
          dimmed = true;
        } else if (i === state.whActiveSeg.down_valve_idx) {
          hex = "#a855f7";
        } else if (i === state.whActiveSeg.up_valve_idx) {
          hex = "#38bdf8";
        } else {
          hex = colorForFh(nh.fh);
        }
      } else if (hlSet && !hlSet.has(i)) {
        dimmed = true;
      } else if (sens) {
        var sn = sens.nodes[i];
        if (i === sens.source_node_idx) hex = "#ffffff";
        else if (sn.blocked_by_prv || Math.abs(sn.dh_dhh_m_per_hh) < 1e-9) dimmed = true;
        else hex = colorForSensitivity(sn.dh_dhh_m_per_hh, sens.min_dh_dhh_m_per_hh);
      } else if (isSpotlight) {
        var na = attr.node_attribution[i];
        if (Math.abs(na.delta_fh) < 0.05) dimmed = true;
        else hex = colorForDeltaFh(na.delta_fh);
      } else {
        hex = colorForFh(nh.fh);
      }

      if (i === state.selectedNodeIdx) {
        dimmed = false;
      }

      var outlineMesh = mesh.userData ? mesh.userData.outlineMesh : null;
      if (dimmed) {
        mesh.material.color.setHex(0x64748b);
        mesh.material.transparent = true;
        mesh.material.opacity = 0.22;
        if (outlineMesh) {
          outlineMesh.material.color.setHex(0x475569);
          outlineMesh.material.transparent = true;
          outlineMesh.material.opacity = 0.14;
        }
      } else {
        mesh.material.color.set(hex);
        mesh.material.transparent = false;
        mesh.material.opacity = 1.0;
        if (outlineMesh) {
          outlineMesh.material.color.setHex(i === state.selectedNodeIdx ? 0x00f5ff : mesh.userData.baseOutlineHex);
          outlineMesh.material.transparent = false;
          outlineMesh.material.opacity = 1.0;
        }
      }

      // 若节点配置了减压设施，加绘醒目金/青色环标识
      if (nh.prv_mode && nh.prv_mode !== "none") {
        var rColor = nh.prv_active ? 0xfbbf24 : 0x94a3b8;
        var rMat = new THREE.MeshBasicMaterial({ color: rColor });
        var ring = new THREE.Mesh(ringGeo, rMat);
        ring.position.set(pos.x, pos.y + 8, pos.z);
        gfx.prvRingGroup.add(ring);
        gfx.prvRingEntries.push({ mesh: ring, nodeIdx: i });
      }
    }

    updateNodeCameraScales(true);
  }

  function updateHazards3D() {
    gfx.hazardGroup.visible = state.layers.hazards;
    var zEx = state.zExag;
    for (var i = 0; i < gfx.hazardMeshes.length; i++) {
      var m = gfx.hazardMeshes[i];
      var d = m.userData.data;
      var xyz = d.local_xyz;
      var p = localToThree(xyz[0], xyz[1], xyz[2], zEx);
      p.y += (m.userData.hazardType === "crest" ? 18 : 14);
      m.position.copy(p);
    }
  }

  function updateBeacons3D() {
    clearGroup(gfx.beaconGroup);
    if (!state.attribution || state.attribution.group_count === 0) return;

    var groups = state.attribution.change_groups;
    var seenNodes = new Set();
    var zEx = state.zExag;

    for (var i = 0; i < groups.length; i++) {
      var g = groups[i];
      var ni = g.source_node_idx;
      if (seenNodes.has(ni)) continue;
      seenNodes.add(ni);

      var nd = state.bundle.nodes[ni];
      var basePos = localToThree(nd.local_ground[0], nd.local_ground[1], nd.local_ground[2], zEx);
      var pillarH = 140;

      // 发光半透明信标柱
      var colHex = g.kind === "node_prv" ? 0xfbbf24 : (g.kind === "node_hh" ? 0x38bdf8 : 0xf43f5e);
      var cylGeo = new THREE.CylinderGeometry(3.2, 6.5, pillarH, 10);
      var cylMat = new THREE.MeshBasicMaterial({
        color: colHex,
        transparent: true,
        opacity: 0.65,
        depthWrite: false
      });
      var cyl = new THREE.Mesh(cylGeo, cylMat);
      cyl.position.set(basePos.x, basePos.y + pillarH * 0.5, basePos.z);
      gfx.beaconGroup.add(cyl);

      // 顶端菱形信标头
      var octGeo = new THREE.OctahedronGeometry(12, 0);
      var octMat = new THREE.MeshBasicMaterial({ color: colHex });
      var oct = new THREE.Mesh(octGeo, octMat);
      oct.position.set(basePos.x, basePos.y + pillarH + 14, basePos.z);
      oct.userData = { kind: "node", nodeIdx: ni };
      gfx.beaconGroup.add(oct);
    }
  }

  function makeCurtainRefSprite(text) {
    var cv = document.createElement("canvas");
    cv.width = 240;
    cv.height = 60;
    var ctx = cv.getContext("2d");
    ctx.clearRect(0, 0, cv.width, cv.height);
    ctx.fillStyle = "rgba(28, 20, 6, 0.90)";
    ctx.strokeStyle = "#fbbf24";
    ctx.lineWidth = 3;
    ctx.beginPath();
    if (ctx.roundRect) ctx.roundRect(6, 6, 228, 48, 12);
    else ctx.rect(6, 6, 228, 48);
    ctx.fill();
    ctx.stroke();
    ctx.fillStyle = "#fef08a";
    ctx.font = "bold 24px 'Microsoft YaHei', Consolas, sans-serif";
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.fillText(text, 120, 31);

    var tex = new THREE.CanvasTexture(cv);
    tex.minFilter = THREE.LinearFilter;
    var mat = new THREE.SpriteMaterial({
      map: tex,
      transparent: true,
      depthTest: false,
      depthWrite: false
    });
    var sp = new THREE.Sprite(mat);
    sp.scale.set(175, 44, 1);
    sp.renderOrder = 9;
    return sp;
  }

  function buildDashedRibbonMesh(pts3, halfH, dashLen, gapLen, colorHex, opacity) {
    var period = dashLen + gapLen;
    var verts = [];
    var cumDist = 0;
    var pA = new THREE.Vector3();
    var pB = new THREE.Vector3();

    for (var i = 0; i < pts3.length - 1; i++) {
      var s0 = pts3[i];
      var s1 = pts3[i + 1];
      var segLen = s0.distanceTo(s1);
      if (segLen < 1e-4) continue;

      var posInSeg = 0;
      while (posInSeg < segLen - 1e-4) {
        var mod = (cumDist + posInSeg) % period;
        var inDash = mod < dashLen;
        var stepRem = inDash ? (dashLen - mod) : (period - mod);
        var nextPos = Math.min(segLen, posInSeg + stepRem);
        if (inDash && nextPos > posInSeg + 1e-4) {
          pA.lerpVectors(s0, s1, posInSeg / segLen);
          pB.lerpVectors(s0, s1, nextPos / segLen);
          verts.push(
            pA.x, pA.y - halfH, pA.z,
            pB.x, pB.y - halfH, pB.z,
            pB.x, pB.y + halfH, pB.z,
            pA.x, pA.y - halfH, pA.z,
            pB.x, pB.y + halfH, pB.z,
            pA.x, pA.y + halfH, pA.z
          );
        }
        posInSeg = nextPos;
      }
      cumDist += segLen;
    }

    if (!verts.length) return null;
    var geo = new THREE.BufferGeometry();
    geo.setAttribute("position", new THREE.Float32BufferAttribute(verts, 3));
    var mat = new THREE.MeshBasicMaterial({
      color: colorHex,
      transparent: opacity < 1.0,
      opacity: opacity,
      side: THREE.DoubleSide,
      depthWrite: false
    });
    var mesh = new THREE.Mesh(geo, mat);
    mesh.renderOrder = 7;
    return mesh;
  }

  function updateHglCurtain3D() {
    clearGroup(gfx.curtainGroup);
    gfx.curtainGroup.visible = state.layers.curtain;
    if (!state.layers.curtain || state.profileTargetIdx === null) return;

    var hyd = state.hydCurr;
    var zEx = state.zExag;
    var oZ = state.origin.z;
    var refHeadM = Number(state.curtainRefHeadM) || 0;
    var showRefHead = !!(state.layers.curtainRefHead && refHeadM > 0);

    // 回溯 root -> profileTargetIdx 边链
    var edgeChain = [];
    var cur = state.profileTargetIdx;
    while (state.parentEdge[cur] !== null) {
      var pe = state.parentEdge[cur];
      edgeChain.push([pe[0], cur, pe[1]]);
      cur = pe[0];
    }
    edgeChain.reverse();
    if (edgeChain.length === 0) return;

    // 收集沿路径的 (底点管中心, 顶点HGL) 对，支持 PRV 处垂直跌水双点
    var ribbonPairs = []; // [{ bot: Vector3, top: Vector3 }]
    var topLinePts = [];
    var pipeLinePts = [];
    var refLinePts = [];

    for (var ei = 0; ei < edgeChain.length; ei++) {
      var u = edgeChain[ei][0];
      var v = edgeChain[ei][1];
      var pi = edgeChain[ei][2];
      var pm = state.pipeByPi[pi];
      var ph = hyd.pipe_hyd[pi];
      var pts = pm.local_pipe_pts;
      var samples = pm.profile_samples;

      for (var k = 0; k < pts.length; k++) {
        var frac = (samples && samples[k]) ? samples[k].frac : (k / Math.max(1, pts.length - 1));
        var hglHere = ph.hgl_u - frac * ph.hw;
        var lx = pts[k][0], ly = pts[k][1], lzPipe = pts[k][2];
        var lzHgl = hglHere - oZ;
        var bot = localToThree(lx, ly, lzPipe + PIPE_VISUAL_Z_OFFSET, zEx);
        var top = localToThree(lx, ly, lzHgl, zEx);

        // 避免相邻段首尾重复（PRV 跌水点除外）
        if (k === 0 && ribbonPairs.length > 0) {
          var prevTop = ribbonPairs[ribbonPairs.length - 1].top;
          if (prevTop.distanceTo(top) < 0.05) continue;
        }
        ribbonPairs.push({ bot: bot, top: top });
        topLinePts.push(top);
        pipeLinePts.push(bot);
        if (showRefHead) {
          refLinePts.push(localToThree(lx, ly, lzPipe + PIPE_VISUAL_Z_OFFSET + refHeadM, zEx));
        }
      }

      // 若终点 v 存在生效压降，插入减压后垂直跌水点
      var nhV = hyd.node_hyd[v];
      if (Math.abs(nhV.hgl_in - nhV.hgl) > 0.05) {
        var lastPt = pts[pts.length - 1];
        var botAfter = localToThree(lastPt[0], lastPt[1], lastPt[2] + PIPE_VISUAL_Z_OFFSET, zEx);
        var topAfter = localToThree(lastPt[0], lastPt[1], nhV.hgl - oZ, zEx);
        ribbonPairs.push({ bot: botAfter, top: topAfter });
        topLinePts.push(topAfter);
      }
    }

    if (ribbonPairs.length < 2) return;

    // 构造立体幕墙三角形网格
    var verts = [];
    for (var r = 0; r < ribbonPairs.length - 1; r++) {
      var b0 = ribbonPairs[r].bot, t0 = ribbonPairs[r].top;
      var b1 = ribbonPairs[r + 1].bot, t1 = ribbonPairs[r + 1].top;
      verts.push(b0.x, b0.y, b0.z, b1.x, b1.y, b1.z, t1.x, t1.y, t1.z);
      verts.push(b0.x, b0.y, b0.z, t1.x, t1.y, t1.z, t0.x, t0.y, t0.z);
    }
    var curGeo = new THREE.BufferGeometry();
    curGeo.setAttribute("position", new THREE.Float32BufferAttribute(verts, 3));
    var curMat = new THREE.MeshBasicMaterial({
      color: state.condition === "dynamic" ? 0x38bdf8 : 0xa855f7,
      transparent: true,
      opacity: 0.28,
      side: THREE.DoubleSide,
      depthWrite: false
    });
    var curMesh = new THREE.Mesh(curGeo, curMat);
    curMesh.renderOrder = 5;
    gfx.curtainGroup.add(curMesh);

    // 顶部 HGL 亮线
    var topGeo = new THREE.BufferGeometry().setFromPoints(topLinePts);
    var topMat = new THREE.LineBasicMaterial({ color: state.condition === "dynamic" ? 0x7dd3fc : 0xd8b4fe });
    gfx.curtainGroup.add(new THREE.Line(topGeo, topMat));

    // 路径高亮管线白/金线
    var botGeo = new THREE.BufferGeometry().setFromPoints(pipeLinePts);
    var botMat = new THREE.LineBasicMaterial({ color: 0xfef08a });
    gfx.curtainGroup.add(new THREE.Line(botGeo, botMat));

    // 幕墙水头参考线（管中心以上 refHeadM 米，金橙色加粗虚线带 + 高亮虚线核心 + 标注浮标）
    if (showRefHead && refLinePts.length >= 2) {
      var ribbonHalfH = Math.max(1.8, 0.55 * zEx);
      var dashRibbon = buildDashedRibbonMesh(refLinePts, ribbonHalfH, 24, 14, 0xfbbf24, 0.90);
      if (dashRibbon) gfx.curtainGroup.add(dashRibbon);

      var refGeo = new THREE.BufferGeometry().setFromPoints(refLinePts);
      var refMat = new THREE.LineDashedMaterial({
        color: 0xfef08a,
        dashSize: 24,
        gapSize: 14
      });
      var refLine = new THREE.Line(refGeo, refMat);
      refLine.computeLineDistances();
      refLine.renderOrder = 8;
      gfx.curtainGroup.add(refLine);

      var refLabelText = formatRefHeadNum(refHeadM) + "m 参考线";
      var endPt = refLinePts[refLinePts.length - 1];
      var endSprite = makeCurtainRefSprite(refLabelText);
      endSprite.position.set(endPt.x, endPt.y + 24, endPt.z);
      gfx.curtainGroup.add(endSprite);

      if (refLinePts.length >= 6) {
        var midPt = refLinePts[Math.floor(refLinePts.length * 0.5)];
        if (midPt.distanceTo(endPt) > 360) {
          var midSprite = makeCurtainRefSprite(refLabelText);
          midSprite.position.set(midPt.x, midPt.y + 24, midPt.z);
          gfx.curtainGroup.add(midSprite);
        }
      }
    }
  }

  function updateCustomZones3D() {
    clearGroup(gfx.customZoneGroup);
    gfx.customZoneGroup.visible = state.layers.customZones;
    var czs = state.scenario.custom_zones || [];
    if (!czs.length) return;

    var zEx = state.zExag;
    var o = state.origin;
    var meanZ = 15.0; // 在局部地形上方柔和悬浮显示
    for (var i = 0; i < czs.length; i++) {
      var poly = czs[i].polygon || [];
      if (poly.length < 3) continue;
      // 用片区内节点平均高程作为边界高程
      var zSum = 0, zCnt = 0;
      if (state.zones && state.zones.custom_zones[i]) {
        var nidxs = state.zones.custom_zones[i].node_idxs;
        for (var j = 0; j < nidxs.length; j++) {
          zSum += state.bundle.nodes[nidxs[j]].local_ground[2];
          zCnt++;
        }
      }
      var lz = zCnt > 0 ? (zSum / zCnt + 4.0) : meanZ;
      var pts3 = [];
      for (var k = 0; k < poly.length; k++) {
        pts3.push(localToThree(Number(poly[k][0]) - o.x, Number(poly[k][1]) - o.y, lz, zEx));
      }
      pts3.push(pts3[0].clone());
      var lGeo = new THREE.BufferGeometry().setFromPoints(pts3);
      var lMat = new THREE.LineBasicMaterial({ color: 0x22d3ee });
      gfx.customZoneGroup.add(new THREE.Line(lGeo, lMat));
    }
  }

  function clearGroup(group) {
    if (!group) return;
    while (group.children.length > 0) {
      var ch = group.children[0];
      if (ch.children && ch.children.length > 0) {
        clearGroup(ch);
      }
      group.remove(ch);
      if (ch.geometry) ch.geometry.dispose();
      if (ch.material) {
        var mats = Array.isArray(ch.material) ? ch.material : [ch.material];
        for (var mi = 0; mi < mats.length; mi++) {
          if (mats[mi].map) mats[mi].map.dispose();
          mats[mi].dispose();
        }
      }
    }
  }

  // =========================================================================
  // 7. 相机控制（3D 自由拉动 / 2D 自由平面旋转 / 指南针罗盘 / 视距 LOD 标签）
  // =========================================================================
  function applyCameraMouseBindings() {
    if (!gfx.controls) return;
    gfx.controls.screenSpacePanning = true;
    gfx.controls.enablePan = true;

    var hintEl = $("viewport-nav-hint");
    var rot2dBar = $("rot2d-bar");
    var navGroup = $("nav-tool-group");

    if (state.viewMode === "2d") {
      gfx.controls.enableRotate = false;
      gfx.controls.mouseButtons = {
        LEFT: THREE.MOUSE.PAN,
        MIDDLE: THREE.MOUSE.PAN,
        RIGHT: -1
      };
      if (rot2dBar) rot2dBar.classList.remove("hidden");
      if (navGroup) navGroup.style.opacity = "0.45";
      if (hintEl) hintEl.textContent = "2D平面: 左/中键自由拉动平移 · 右键水平拖动或 Q/E 旋转 · 滚轮缩放";
    } else {
      gfx.controls.enableRotate = true;
      if (state.navTool === "pan") {
        gfx.controls.mouseButtons = {
          LEFT: THREE.MOUSE.PAN,
          MIDDLE: THREE.MOUSE.PAN,
          RIGHT: THREE.MOUSE.ROTATE
        };
        if (hintEl) hintEl.textContent = "3D抓手: 左键自由拉动平移 · 右键旋转视角 · 滚轮缩放";
      } else {
        gfx.controls.mouseButtons = {
          LEFT: THREE.MOUSE.ROTATE,
          MIDDLE: THREE.MOUSE.PAN,
          RIGHT: THREE.MOUSE.PAN
        };
        if (hintEl) hintEl.textContent = "3D: 左键旋转 · 中/右键拉动平移 · 滚轮缩放";
      }
      if (rot2dBar) rot2dBar.classList.add("hidden");
      if (navGroup) navGroup.style.opacity = "1";
    }

    document.querySelectorAll("#nav-tool-group .seg-btn[data-nav]").forEach(function (b) {
      b.classList.toggle("active", b.dataset.nav === state.navTool);
    });
  }

  function apply2DRotation(deg) {
    var d = ((Number(deg) || 0) % 360 + 540) % 360 - 180;
    if (d <= -180) d += 360;
    state.yaw2dDeg = d;

    var slider = $("rot2d-slider");
    var valEl = $("rot2d-val");
    if (slider) slider.value = String(Math.round(d));
    if (valEl) valEl.textContent = Math.round(d) + "°";

    if (state.viewMode === "2d" && gfx.orthoCam && gfx.controls) {
      var rad = THREE.MathUtils.degToRad(d);
      var tgt = gfx.controls.target;
      gfx.orthoCam.position.set(tgt.x, tgt.y + 4000, tgt.z);
      gfx.orthoCam.up.set(-Math.sin(rad), 0, -Math.cos(rad));
      gfx.orthoCam.lookAt(tgt);
      gfx.orthoCam.updateMatrixWorld(true);
      gfx.needsLabelUpdate = true;
      updateProfileCursorTags();
    }
    updateCompassUI();
  }

  function updateCompassUI() {
    var dial = $("compass-dial");
    var angEl = $("compass-angle");
    if (!dial || !angEl || !gfx.controls) return;

    var needleDeg = 0;
    var displayDeg = 0;
    if (state.viewMode === "2d") {
      needleDeg = state.yaw2dDeg;
      displayDeg = Math.round(((state.yaw2dDeg % 360) + 360) % 360) % 360;
    } else if (gfx.perspCam) {
      var fx = gfx.controls.target.x - gfx.perspCam.position.x;
      var fz = gfx.controls.target.z - gfx.perspCam.position.z;
      var azRad = Math.atan2(fx, -fz);
      var headingDeg = THREE.MathUtils.radToDeg(azRad);
      needleDeg = -headingDeg;
      displayDeg = Math.round(((headingDeg % 360) + 360) % 360) % 360;
    }
    dial.setAttribute("transform", "rotate(" + needleDeg.toFixed(1) + " 32 32)");
    angEl.textContent = displayDeg + "°";
  }

  function resetCompassNorth() {
    if (!gfx.controls) return;
    if (state.viewMode === "2d") {
      apply2DRotation(0);
      showToast("2D 平面视角已回正北 (0°)", "");
      return;
    }
    var tgt = gfx.controls.target.clone();
    var camPos = gfx.perspCam.position;
    var dy = camPos.y - tgt.y;
    var hDist = Math.max(40, Math.hypot(camPos.x - tgt.x, camPos.z - tgt.z));
    var dstPos = new THREE.Vector3(tgt.x, tgt.y + dy, tgt.z + hDist);
    flyCameraTo(tgt, dstPos);
    showToast("3D 视角已回正北 (0°)", "");
  }

  function setViewMode(mode) {
    state.viewMode = mode;
    var container = gfx.container;
    var w = container.clientWidth || 800;
    var h = container.clientHeight || 500;
    var asp = w / h;
    var tgt = gfx.controls.target.clone();

    if (mode === "2d") {
      var dist = gfx.perspCam.position.distanceTo(tgt);
      var halfH = Math.max(250, dist * Math.tan(THREE.MathUtils.degToRad(22)));
      gfx.orthoCam.left = -halfH * asp;
      gfx.orthoCam.right = halfH * asp;
      gfx.orthoCam.top = halfH;
      gfx.orthoCam.bottom = -halfH;
      gfx.orthoCam.zoom = 1;
      var rad = THREE.MathUtils.degToRad(state.yaw2dDeg);
      gfx.orthoCam.position.set(tgt.x, tgt.y + 4000, tgt.z);
      gfx.orthoCam.up.set(-Math.sin(rad), 0, -Math.cos(rad));
      gfx.orthoCam.lookAt(tgt);
      gfx.orthoCam.updateProjectionMatrix();
      gfx.orthoCam.updateMatrixWorld(true);

      gfx.camera = gfx.orthoCam;
      gfx.controls.object = gfx.orthoCam;
      applyCameraMouseBindings();
      gfx.controls.update();
      gfx.orthoCam.updateMatrixWorld(true);
    } else {
      var orthoHalfH = (gfx.orthoCam.top - gfx.orthoCam.bottom) * 0.5 / Math.max(0.05, gfx.orthoCam.zoom);
      var newDist = Math.max(300, orthoHalfH / Math.tan(THREE.MathUtils.degToRad(22)));
      gfx.perspCam.aspect = asp;
      gfx.perspCam.up.set(0, 1, 0);
      gfx.perspCam.position.set(tgt.x + newDist * 0.45, tgt.y + newDist * 0.65, tgt.z + newDist * 0.65);
      gfx.perspCam.lookAt(tgt);
      gfx.perspCam.updateProjectionMatrix();

      gfx.camera = gfx.perspCam;
      gfx.controls.object = gfx.perspCam;
      applyCameraMouseBindings();
      gfx.controls.update();
    }

    document.querySelectorAll("#view-group .seg-btn[data-view]").forEach(function (b) {
      b.classList.toggle("active", b.dataset.view === mode);
    });
    updateCompassUI();
    gfx.needsLabelUpdate = true;
    gfx.needsNodeScaleUpdate = true;
    updateProfileCursorTags();
  }

  function resetCameraView(animate) {
    var c = gfx.boundCenter || new THREE.Vector3(0, 0, 0);
    var r = gfx.boundRadius || 1600;
    if (state.viewMode === "2d") {
      var w = gfx.container.clientWidth || 800;
      var h = gfx.container.clientHeight || 500;
      var asp = w / h;
      var halfH = r * 1.05;
      gfx.orthoCam.left = -halfH * asp;
      gfx.orthoCam.right = halfH * asp;
      gfx.orthoCam.top = halfH;
      gfx.orthoCam.bottom = -halfH;
      gfx.orthoCam.zoom = 1;
      gfx.controls.target.copy(c);
      apply2DRotation(0);
      gfx.orthoCam.updateProjectionMatrix();
      gfx.controls.update();
      gfx.orthoCam.updateMatrixWorld(true);
      gfx.needsLabelUpdate = true;
      gfx.needsNodeScaleUpdate = true;
      updateCompassUI();
      return;
    }
    var dstPos = new THREE.Vector3(c.x + r * 0.85, c.y + r * 0.88, c.z + r * 1.15);
    if (animate) {
      flyCameraTo(c, dstPos);
    } else {
      gfx.perspCam.position.copy(dstPos);
      gfx.controls.target.copy(c);
      gfx.controls.update();
      gfx.needsLabelUpdate = true;
      gfx.needsNodeScaleUpdate = true;
      updateNodeCameraScales(true);
      updateCompassUI();
    }
  }

  function flyCameraTo(targetVec, camPosVec) {
    if (state.viewMode === "2d") {
      var rad = THREE.MathUtils.degToRad(state.yaw2dDeg);
      gfx.orthoCam.position.set(targetVec.x, targetVec.y + 4000, targetVec.z);
      gfx.orthoCam.up.set(-Math.sin(rad), 0, -Math.cos(rad));
      gfx.controls.target.copy(targetVec);
      gfx.orthoCam.zoom = Math.max(gfx.orthoCam.zoom, 2.2);
      gfx.orthoCam.updateProjectionMatrix();
      gfx.orthoCam.lookAt(targetVec);
      gfx.controls.update();
      gfx.orthoCam.updateMatrixWorld(true);
      gfx.needsLabelUpdate = true;
      gfx.needsNodeScaleUpdate = true;
      updateNodeCameraScales(true);
      updateCompassUI();
      updateProfileCursorTags();
      return;
    }
    var dstPos = camPosVec || new THREE.Vector3(targetVec.x + 260, targetVec.y + 240, targetVec.z + 320);
    gfx.flyAnim = {
      startTime: performance.now(),
      duration: 520,
      fromPos: gfx.camera.position.clone(),
      toPos: dstPos,
      fromTgt: gfx.controls.target.clone(),
      toTgt: targetVec.clone()
    };
  }

  function focusOnNode(nodeIdx) {
    var nd = state.bundle.nodes[nodeIdx];
    if (!nd) return;
    var p = localToThree(nd.local_ground[0], nd.local_ground[1], nd.local_ground[2], state.zExag);
    flyCameraTo(p);
  }

  function focusOnNodesBox(nodeIdxs) {
    if (!nodeIdxs || !nodeIdxs.length) return;
    var minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity, minZ = Infinity, maxZ = -Infinity;
    for (var i = 0; i < nodeIdxs.length; i++) {
      var nd = state.bundle.nodes[nodeIdxs[i]];
      var p = localToThree(nd.local_ground[0], nd.local_ground[1], nd.local_ground[2], state.zExag);
      if (p.x < minX) minX = p.x; if (p.x > maxX) maxX = p.x;
      if (p.y < minY) minY = p.y; if (p.y > maxY) maxY = p.y;
      if (p.z < minZ) minZ = p.z; if (p.z > maxZ) maxZ = p.z;
    }
    var center = new THREE.Vector3((minX + maxX) * 0.5, (minY + maxY) * 0.5, (minZ + maxZ) * 0.5);
    var span = Math.max(220, Math.hypot(maxX - minX, maxZ - minZ));
    var dstPos = new THREE.Vector3(center.x + span * 0.75, center.y + span * 0.75, center.z + span * 0.95);
    flyCameraTo(center, dstPos);
  }

  function updateNodeLabelsLOD() {
    var layer = $("labels-layer");
    if (!layer) return;
    if (!state.layers.labels || !state.bundle || !state.hydCurr) {
      layer.innerHTML = "";
      return;
    }

    var w = gfx.container.clientWidth;
    var h = gfx.container.clientHeight;
    var camPos = gfx.camera.position;
    var nodes = state.bundle.nodes;
    var rootIdx = state.bundle.topology.root_idx;
    var hyd = state.hydCurr;

    // 收集改动源节点集合
    var beaconSet = new Set();
    if (state.attribution && state.attribution.change_groups) {
      state.attribution.change_groups.forEach(function (g) { beaconSet.add(g.source_node_idx); });
    }

    var cands = [];
    var proj = new THREE.Vector3();
    for (var i = 0; i < nodes.length; i++) {
      var mesh = gfx.nodeMeshes[i];
      if (!mesh) continue;
      proj.copy(mesh.position);
      proj.y += 10;
      proj.project(gfx.camera);
      if (proj.z < -1 || proj.z > 1) continue;
      var sx = (proj.x * 0.5 + 0.5) * w;
      var sy = (-proj.y * 0.5 + 0.5) * h;
      if (sx < 10 || sx > w - 10 || sy < 10 || sy > h - 10) continue;

      var dist = camPos.distanceTo(mesh.position);
      var nh = hyd.node_hyd[i];
      var prio = 1;
      var cls = "node-label-tag";
      if (i === state.selectedNodeIdx) { prio = 100; cls += " selected"; }
      else if (i === state.profileTargetIdx) { prio = 92; }
      else if (beaconSet.has(i)) { prio = 90; cls += " beacon"; }
      else if (nh.prv_mode && nh.prv_mode !== "none") { prio = 85; cls += " prv"; }
      else if (i === rootIdx) { prio = 80; cls += " selected"; }
      else if (nodes[i].well_type.indexOf("排气") !== -1 || nodes[i].well_type.indexOf("排泥") !== -1) { prio = 40; }
      else if (nodes[i].well_type.indexOf("阀门") !== -1) { prio = 20; }
      else if (dist > 1100 && state.viewMode === "3d") { continue; }

      cands.push({ idx: i, sx: sx, sy: sy, prio: prio, dist: dist, cls: cls, text: nodes[i].node_number });
    }

    cands.sort(function (a, b) {
      if (b.prio !== a.prio) return b.prio - a.prio;
      return a.dist - b.dist;
    });

    // 简单 2D 屏幕防重叠过滤（最多显示 45 个清晰标签）
    var placed = [];
    var htmlParts = [];
    var maxLabels = 45;
    for (var c = 0; c < cands.length && placed.length < maxLabels; c++) {
      var it = cands[c];
      var overlap = false;
      for (var p = 0; p < placed.length; p++) {
        if (Math.abs(it.sx - placed[p].sx) < 58 && Math.abs(it.sy - placed[p].sy) < 18) {
          overlap = true;
          break;
        }
      }
      if (overlap && it.prio < 80) continue;
      placed.push(it);
      htmlParts.push(
        '<div class="' + it.cls + '" data-node-idx="' + it.idx + '" style="left:' + it.sx.toFixed(1) + 'px;top:' + it.sy.toFixed(1) + 'px;">' +
        escHtml(it.text) + '</div>'
      );
    }
    layer.innerHTML = htmlParts.join("");
  }

  function animateLoop() {
    requestAnimationFrame(animateLoop);
    if (gfx.flyAnim) {
      var now = performance.now();
      var t = Math.min(1.0, (now - gfx.flyAnim.startTime) / gfx.flyAnim.duration);
      var ease = 1 - Math.pow(1 - t, 3);
      gfx.camera.position.lerpVectors(gfx.flyAnim.fromPos, gfx.flyAnim.toPos, ease);
      gfx.controls.target.lerpVectors(gfx.flyAnim.fromTgt, gfx.flyAnim.toTgt, ease);
      if (t >= 1.0) gfx.flyAnim = null;
      gfx.needsLabelUpdate = true;
      gfx.needsNodeScaleUpdate = true;
      updateCompassUI();
    }
    gfx.controls.update();
    if (state.viewMode === "2d" && gfx.orthoCam) {
      gfx.orthoCam.updateMatrixWorld();
    }
    if (gfx.needsNodeScaleUpdate) {
      updateNodeCameraScales(false);
    }

    // 纵断面联动地面脉冲圆环动画
    var elapsed = gfx.clock ? gfx.clock.getElapsedTime() : 0;
    var pulse = 1.0 + 0.22 * Math.sin(elapsed * 6.0);
    if (gfx.profHoverMarker && gfx.profHoverMarker.group.visible) {
      gfx.profHoverMarker.ring.scale.set(pulse, 1, pulse);
    }
    if (gfx.profLockMarker && gfx.profLockMarker.group.visible) {
      gfx.profLockMarker.ring.scale.set(1.0 + 0.14 * Math.sin(elapsed * 4.0), 1, 1.0 + 0.14 * Math.sin(elapsed * 4.0));
    }

    gfx.renderer.render(gfx.scene, gfx.camera);
    if (gfx.needsLabelUpdate) {
      gfx.needsLabelUpdate = false;
      updateNodeLabelsLOD();
      updateProfileCursorTags();
      updateWh3DTags();
    }
  }

  function handleResize() {
    if (!gfx.renderer || !gfx.container) return;
    var w = gfx.container.clientWidth || 800;
    var h = gfx.container.clientHeight || 500;
    var asp = w / h;
    gfx.perspCam.aspect = asp;
    gfx.perspCam.updateProjectionMatrix();
    var halfH = (gfx.orthoCam.top - gfx.orthoCam.bottom) * 0.5;
    gfx.orthoCam.left = -halfH * asp;
    gfx.orthoCam.right = halfH * asp;
    gfx.orthoCam.updateProjectionMatrix();
    gfx.renderer.setSize(w, h);
    gfx.needsLabelUpdate = true;
    gfx.needsNodeScaleUpdate = true;
    closeNodeContextMenu();
    renderProfileCanvas();
    if (state.bottomView === "wh_moc") renderWhCharts();
  }

  // =========================================================================
  // 8. 3D 鼠标拾取（含 18px 屏幕空间智能吸附）与 Tooltip
  // =========================================================================
  function raycastViewport(ev) {
    var rect = gfx.renderer.domElement.getBoundingClientRect();
    var mx = ev.clientX - rect.left;
    var my = ev.clientY - rect.top;
    gfx.mouseNdc.x = (mx / rect.width) * 2 - 1;
    gfx.mouseNdc.y = -(my / rect.height) * 2 + 1;
    gfx.raycaster.setFromCamera(gfx.mouseNdc, gfx.camera);

    // 1) 优先精确射线检测隐患标牌 & 节点
    var targets = [];
    if (state.layers.hazards) targets = targets.concat(gfx.hazardMeshes);
    if (state.layers.nodes) targets = targets.concat(gfx.nodeMeshes);
    var hits = gfx.raycaster.intersectObjects(targets, false);
    if (hits.length > 0) {
      return { type: hits[0].object.userData.kind, data: hits[0].object.userData };
    }

    // 2) 18px 屏幕空间智能吸附最近可见节点（彻底解决远距点不中节点问题）
    if (state.layers.nodes && gfx.nodeMeshes.length > 0) {
      var snapRadiusPx = 18;
      var bestIdx = null;
      var bestDistPx = snapRadiusPx + 0.001;
      var bestDepth = Infinity;
      var proj = new THREE.Vector3();
      for (var i = 0; i < gfx.nodeMeshes.length; i++) {
        var nm = gfx.nodeMeshes[i];
        if (!nm || !nm.visible) continue;
        proj.copy(nm.position).project(gfx.camera);
        if (proj.z < -1 || proj.z > 1) continue;
        var sx = (proj.x * 0.5 + 0.5) * rect.width;
        var sy = (-proj.y * 0.5 + 0.5) * rect.height;
        var dPx = Math.hypot(sx - mx, sy - my);
        if (dPx <= snapRadiusPx && (dPx < bestDistPx - 1.5 || (Math.abs(dPx - bestDistPx) <= 1.5 && proj.z < bestDepth))) {
          bestDistPx = dPx;
          bestDepth = proj.z;
          bestIdx = i;
        }
      }
      if (bestIdx !== null) {
        return { type: "node", data: { kind: "node", nodeIdx: bestIdx } };
      }
    }

    // 3) 检测 3D 管段实例
    var pipeTargets = [];
    if (gfx.activePipeMesh) pipeTargets.push(gfx.activePipeMesh);
    if (gfx.dimmedPipeMesh) pipeTargets.push(gfx.dimmedPipeMesh);
    var pipeHits = pipeTargets.length ? gfx.raycaster.intersectObjects(pipeTargets, false) : [];
    if (pipeHits.length > 0 && pipeHits[0].instanceId !== undefined) {
      var sm = gfx.segMeta[pipeHits[0].instanceId];
      if (sm) return { type: "pipe", pi: sm.pi };
    }
    return null;
  }

  function raycastNodeOnly(ev) {
    if (!state.layers.nodes || !gfx.nodeMeshes || !gfx.nodeMeshes.length) return null;
    var rect = gfx.renderer.domElement.getBoundingClientRect();
    var mx = ev.clientX - rect.left;
    var my = ev.clientY - rect.top;
    gfx.mouseNdc.x = (mx / rect.width) * 2 - 1;
    gfx.mouseNdc.y = -(my / rect.height) * 2 + 1;
    gfx.raycaster.setFromCamera(gfx.mouseNdc, gfx.camera);

    var hits = gfx.raycaster.intersectObjects(gfx.nodeMeshes, false);
    if (hits.length > 0 && hits[0].object && hits[0].object.userData && hits[0].object.userData.kind === "node") {
      return hits[0].object.userData.nodeIdx;
    }

    var snapRadiusPx = 18;
    var bestIdx = null;
    var bestDistPx = snapRadiusPx + 0.001;
    var bestDepth = Infinity;
    var proj = new THREE.Vector3();
    for (var i = 0; i < gfx.nodeMeshes.length; i++) {
      var nm = gfx.nodeMeshes[i];
      if (!nm || !nm.visible) continue;
      proj.copy(nm.position).project(gfx.camera);
      if (proj.z < -1 || proj.z > 1) continue;
      var sx = (proj.x * 0.5 + 0.5) * rect.width;
      var sy = (-proj.y * 0.5 + 0.5) * rect.height;
      var dPx = Math.hypot(sx - mx, sy - my);
      if (dPx <= snapRadiusPx && (dPx < bestDistPx - 1.5 || (Math.abs(dPx - bestDistPx) <= 1.5 && proj.z < bestDepth))) {
        bestDistPx = dPx;
        bestDepth = proj.z;
        bestIdx = i;
      }
    }
    return bestIdx;
  }

  function openNodeContextMenu(nodeIdx, clientX, clientY) {
    var menu = $("node-context-menu");
    var pane = $("viewport-pane");
    if (!menu || !pane || !state.bundle || !state.bundle.nodes[nodeIdx]) return;

    var nd = state.bundle.nodes[nodeIdx];
    gfx.contextMenuNodeIdx = nodeIdx;
    if ($("ncm-title")) {
      $("ncm-title").textContent = nd.node_number + " · " + (nd.well_type || "节点");
    }
    if ($("hover-tooltip")) $("hover-tooltip").classList.add("hidden");

    menu.classList.remove("hidden");
    var rect = pane.getBoundingClientRect();
    var mw = menu.offsetWidth || 195;
    var mh = menu.offsetHeight || 92;
    var x = clientX - rect.left + 4;
    var y = clientY - rect.top + 4;
    if (x + mw > rect.width - 6) x = Math.max(6, clientX - rect.left - mw - 4);
    if (y + mh > rect.height - 6) y = Math.max(6, clientY - rect.top - mh - 4);
    menu.style.left = Math.max(6, x) + "px";
    menu.style.top = Math.max(6, y) + "px";
  }

  function closeNodeContextMenu() {
    var menu = $("node-context-menu");
    if (menu) menu.classList.add("hidden");
    gfx.contextMenuNodeIdx = null;
  }

  function showNodeTooltip(ni, ev) {
    if (!state.bundle || !state.hydDyn || !state.hydSta || !state.zones) return;
    var nd = state.bundle.nodes[ni];
    if (!nd) return;
    var tt = $("hover-tooltip");
    if (!tt) return;

    var rect = gfx.container.getBoundingClientRect();
    var tx = ev.clientX - rect.left + 14;
    var ty = ev.clientY - rect.top + 14;
    if (tx + 250 > rect.width) tx = ev.clientX - rect.left - 250;
    if (ty + 180 > rect.height) ty = ev.clientY - rect.top - 170;
    tt.style.left = Math.max(8, tx) + "px";
    tt.style.top = Math.max(8, ty) + "px";

    var nhD = state.hydDyn.node_hyd[ni];
    var nhS = state.hydSta.node_hyd[ni];
    var pzId = state.zones.node_to_pressure_zone[ni];
    var tbId = state.zones.node_to_topo_zone[ni];
    var pzObj = state.zones.pressure_zones.find(function (z) { return z.zone_id === pzId; });
    var tbObj = state.zones.topo_branches.find(function (z) { return z.zone_id === tbId; });
    var dfhRow = "";
    if (state.attribution && state.attribution.group_count > 0) {
      var na = state.attribution.node_attribution[ni];
      dfhRow = '<div class="tt-row"><span>改动 Δfh</span><strong>' + (na.delta_fh >= 0 ? "+" : "") + na.delta_fh.toFixed(2) + ' m</strong></div>';
    }
    tt.innerHTML =
      '<div class="tt-title">' + escHtml(nd.node_number) + ' · ' + escHtml(nd.well_type) + '</div>' +
      '<div class="tt-row"><span>坐标 X/Y</span><strong>' + nd.x.toFixed(1) + ', ' + nd.y.toFixed(1) + '</strong></div>' +
      '<div class="tt-row"><span>地面 / 管中心高程</span><strong>' + nhD.ground_elev.toFixed(2) + ' / ' + nhD.pipe_elev.toFixed(2) + ' m</strong></div>' +
      '<div class="tt-row"><span>动 / 静自由水头</span><strong>' + nhD.fh.toFixed(2) + ' / ' + nhS.fh.toFixed(2) + ' m</strong></div>' +
      '<div class="tt-row"><span>节点 / 下游户数</span><strong>' + nhD.hh + ' / ' + nhD.sub_hh + ' 户</strong></div>' +
      '<div class="tt-row"><span>压力区 / 支线</span><strong>' + escHtml(pzObj ? pzObj.name : pzId) + ' · ' + escHtml(tbObj ? tbObj.branch_code : "") + '</strong></div>' +
      dfhRow;
    tt.classList.remove("hidden");
  }

  function handleViewportClick(ev) {
    var hit = raycastViewport(ev);
    if (!hit) return;

    if (hit.type === "node") {
      selectNode(hit.data.nodeIdx, false);
    } else if (hit.type === "pipe") {
      selectPipe(hit.pi, false);
    } else if (hit.type === "hazard") {
      var hData = hit.data.data;
      selectPipe(hData.pi, true);
      showToast("已定位空间隐患：" + hData.risk_label + " (" + hData.u_node + "→" + hData.v_node + ")", "warn");
    }
  }

  function handleViewportHover(ev) {
    if (gfx.isPointerDown || gfx.is2DRotating) {
      $("hover-tooltip").classList.add("hidden");
      return;
    }
    var hit = raycastViewport(ev);
    var tt = $("hover-tooltip");
    if (!hit) {
      tt.classList.add("hidden");
      gfx.renderer.domElement.style.cursor = (state.viewMode === "2d" || state.navTool === "pan") ? "grab" : "default";
      return;
    }
    gfx.renderer.domElement.style.cursor = "pointer";

    if (hit.type === "node") {
      showNodeTooltip(hit.data.nodeIdx, ev);
      return;
    }

    var rect = gfx.container.getBoundingClientRect();
    var tx = ev.clientX - rect.left + 14;
    var ty = ev.clientY - rect.top + 14;
    if (tx + 250 > rect.width) tx = ev.clientX - rect.left - 250;
    if (ty + 180 > rect.height) ty = ev.clientY - rect.top - 170;
    tt.style.left = Math.max(8, tx) + "px";
    tt.style.top = Math.max(8, ty) + "px";

    if (hit.type === "pipe") {
      var pi = hit.pi;
      var pm = state.pipeByPi[pi];
      var ph = state.hydCurr.pipe_hyd[pi];
      var uNn = state.bundle.nodes[pm.u_dir].node_number;
      var vNn = state.bundle.nodes[pm.v_dir].node_number;
      tt.innerHTML =
        '<div class="tt-title">管段 ' + escHtml(uNn) + ' → ' + escHtml(vNn) + ' (' + escHtml(pm.line_name) + ')</div>' +
        '<div class="tt-row"><span>管径 / SDR</span><strong>De' + ph.de + ' · ' + escHtml(ph.sdr) + ' (PN' + ph.pn_mpa + ')</strong></div>' +
        '<div class="tt-row"><span>管长 / 流量</span><strong>' + ph.center_len.toFixed(1) + ' m / ' + ph.q_ls.toFixed(3) + ' L/s</strong></div>' +
        '<div class="tt-row"><span>流速 / 水损</span><strong>' + ph.vel.toFixed(3) + ' m/s / ' + ph.hw.toFixed(3) + ' m</strong></div>' +
        '<div class="tt-row"><span>起终水头</span><strong>' + ph.fh_u.toFixed(2) + ' → ' + ph.fh_v.toFixed(2) + ' m</strong></div>';
      tt.classList.remove("hidden");
    } else if (hit.type === "hazard") {
      var hd = hit.data.data;
      tt.innerHTML =
        '<div class="tt-title">⚠ ' + escHtml(hd.risk_label) + '</div>' +
        '<div class="tt-row"><span>所在管段</span><strong>' + escHtml(hd.u_node) + ' → ' + escHtml(hd.v_node) + '</strong></div>' +
        '<div class="tt-row"><span>凸起/下凹幅值</span><strong>' + (hd.excess_m !== undefined ? ("+" + hd.excess_m + " m") : ("-" + hd.depth_m + " m")) + '</strong></div>' +
        '<div class="tt-row"><span>特征高程</span><strong>' + (hd.peak_elev !== undefined ? hd.peak_elev : hd.trough_elev) + ' m</strong></div>';
      tt.classList.remove("hidden");
    }
  }

  function setProfileTarget(nodeIdx, opts) {
    if (nodeIdx === null || nodeIdx === undefined || !state.bundle || !state.bundle.nodes[nodeIdx]) return;
    opts = opts || {};
    var pathChanged = (state.profileTargetIdx !== nodeIdx);
    state.profileTargetIdx = nodeIdx;

    if (opts.select) {
      state.selectedNodeIdx = nodeIdx;
      state.selectedPipePi = state.nodeToInPipe[nodeIdx] !== null
        ? state.nodeToInPipe[nodeIdx]
        : (state.children[nodeIdx].length > 0 ? state.children[nodeIdx][0][1] : null);
    }

    if (pathChanged) {
      state.profLockSample = null;
      updateProfile3DCursor("lock", null);
    }
    state.profile = Solver.computePathProfile(state.bundle, state.hydDyn, state.hydSta, nodeIdx);
    buildProfileSpatialCache();
    populateLeafSelector();
    if (state.whScope === "path_to_node") {
      state.whRes = Solver.computeWaterHammerScreening(state.bundle, state.hydDyn, "path_to_node", null, nodeIdx, state.whParams);
      renderWaterHammerTab();
    }

    updateHglCurtain3D();
    if (opts.select) {
      updatePipes3D();
      updateNodes3D();
      renderEditorTab();
    }
    gfx.needsLabelUpdate = true;
    renderProfileCanvas();
    if (opts.focus) focusOnNode(nodeIdx);

    if (!opts.silent) {
      showToast("已将立体幕墙与纵断面终点设为：" + state.bundle.nodes[nodeIdx].node_number, "success");
    }
  }

  function selectNode(nodeIdx, doFocus) {
    if (nodeIdx === null || nodeIdx === undefined || !state.bundle || !state.bundle.nodes[nodeIdx]) return;
    state.selectedNodeIdx = nodeIdx;
    state.selectedPipePi = state.nodeToInPipe[nodeIdx] !== null
      ? state.nodeToInPipe[nodeIdx]
      : (state.children[nodeIdx].length > 0 ? state.children[nodeIdx][0][1] : null);
    // v1.4：仅选中节点并高亮/定位，不改动当前立体幕墙与纵断面终点
    updatePipes3D();
    updateNodes3D();
    gfx.needsLabelUpdate = true;
    renderProfileCanvas();
    renderEditorTab();
    if (doFocus) focusOnNode(nodeIdx);
  }

  function selectPipe(pi, doFocus) {
    var pm = state.pipeByPi[pi];
    if (!pm) return;
    state.selectedPipePi = pi;
    state.selectedNodeIdx = pm.v_dir;
    // v1.4：仅选中管段并高亮/定位，不改动当前立体幕墙与纵断面终点
    updatePipes3D();
    updateNodes3D();
    gfx.needsLabelUpdate = true;
    renderProfileCanvas();
    renderEditorTab();
    if (doFocus) focusOnNode(pm.v_dir);
  }

  // =========================================================================
  // 8.5 纵断面 ↔ 3D 实时彩色联动标线 & 全网最末端点下拉选择
  // =========================================================================
  function create3DProfileMarker(colorHex) {
    var grp = new THREE.Group();
    grp.visible = false;

    // 1) 醒目垂直联动标线（荧光柱杆，便于 3D/2D 清晰辨认）
    var rodGeo = new THREE.CylinderGeometry(2.4, 2.4, 1.0, 10);
    var rodMat = new THREE.MeshBasicMaterial({
      color: colorHex,
      transparent: true,
      opacity: 0.92,
      depthTest: false
    });
    var rod = new THREE.Mesh(rodGeo, rodMat);
    rod.renderOrder = 14;
    grp.add(rod);

    // 2) 管心高亮发光定位球
    var sphGeo = new THREE.SphereGeometry(10.5, 16, 12);
    var sphMat = new THREE.MeshBasicMaterial({ color: colorHex, depthTest: false });
    var sphere = new THREE.Mesh(sphGeo, sphMat);
    sphere.renderOrder = 15;
    grp.add(sphere);

    // 3) 地面彩色脉冲定位圆环
    var ringGeo = new THREE.RingGeometry(13, 21, 28);
    ringGeo.rotateX(-Math.PI / 2);
    var ringMat = new THREE.MeshBasicMaterial({
      color: colorHex,
      side: THREE.DoubleSide,
      transparent: true,
      opacity: 0.9,
      depthTest: false
    });
    var ring = new THREE.Mesh(ringGeo, ringMat);
    ring.renderOrder = 13;
    grp.add(ring);

    return {
      group: grp,
      rod: rod,
      sphere: sphere,
      ring: ring,
      topWorldPos: new THREE.Vector3(),
      sample: null
    };
  }

  function initProfile3DCursors() {
    if (!gfx.scene) return;
    gfx.profileCursorGroup = new THREE.Group();
    gfx.profHoverMarker = create3DProfileMarker(0x00f5ff); // 荧光青（悬停实时滑动）
    gfx.profLockMarker = create3DProfileMarker(0xfbbf24);  // 荧光金（点击锁定）
    gfx.profileCursorGroup.add(gfx.profHoverMarker.group);
    gfx.profileCursorGroup.add(gfx.profLockMarker.group);
    gfx.scene.add(gfx.profileCursorGroup);
  }

  function buildProfileSpatialCache() {
    state.profileSpatialPts = [];
    if (!state.bundle || !state.hydDyn || !state.hydSta || state.profileTargetIdx === null) return;

    var edgeChain = [];
    var cur = state.profileTargetIdx;
    while (state.parentEdge[cur] !== null) {
      var pe = state.parentEdge[cur];
      edgeChain.push([pe[0], cur, pe[1], pe[2]]);
      cur = pe[0];
    }
    edgeChain.reverse();

    var nodes = state.bundle.nodes;
    var rootIdx = state.bundle.topology.root_idx;
    var coverM = Number((state.scenario.global_params && state.scenario.global_params.cover_m !== undefined)
      ? state.scenario.global_params.cover_m
      : state.bundle.params.cover_m);

    if (edgeChain.length === 0) {
      var rn = nodes[rootIdx];
      var rD = state.hydDyn.node_hyd[rootIdx];
      var rS = state.hydSta.node_hyd[rootIdx];
      state.profileSpatialPts.push({
        station_m: 0,
        lx: rn.local_ground[0],
        ly: rn.local_ground[1],
        ground_elev: rD.ground_elev,
        pipe_elev: rD.pipe_elev,
        hgl_dyn: rD.hgl,
        hgl_sta: rS.hgl,
        fh_dyn: rD.fh,
        fh_sta: rS.fh,
        node_idx: rootIdx,
        node_number: rn.node_number
      });
      return;
    }

    var out = [];
    var cumSta = 0.0;
    for (var ei = 0; ei < edgeChain.length; ei++) {
      var u = edgeChain[ei][0];
      var v = edgeChain[ei][1];
      var pi = edgeChain[ei][2];
      var cl = edgeChain[ei][3];
      var pm = state.pipeByPi[pi];
      var phD = state.hydDyn.pipe_hyd[pi];
      var phS = state.hydSta.pipe_hyd[pi];
      var pts = pm.local_pipe_pts || [];
      var samples = pm.profile_samples || [];
      var useSamples = (samples.length === pts.length && pts.length >= 2);

      // 若无匹配的 profile_samples，按折线几何长度计算 frac
      var cumDist = [0];
      if (!useSamples && pts.length >= 2) {
        for (var dk = 1; dk < pts.length; dk++) {
          var segD = Math.hypot(pts[dk][0] - pts[dk - 1][0], pts[dk][1] - pts[dk - 1][1]);
          cumDist.push(cumDist[dk - 1] + segD);
        }
      }
      var totDist = cumDist[cumDist.length - 1] || 1.0;

      for (var k = 0; k < pts.length; k++) {
        if (ei > 0 && k === 0) continue; // 避免相邻管段端点重复
        var frac = useSamples
          ? Number(samples[k].frac)
          : (pts.length > 1 ? (cumDist[k] / totDist) : 0);
        var sta = cumSta + frac * cl;
        var lx = pts[k][0];
        var ly = pts[k][1];
        var gz;
        if (k === 0) gz = state.hydDyn.node_hyd[u].ground_elev;
        else if (k === pts.length - 1) gz = state.hydDyn.node_hyd[v].ground_elev;
        else if (useSamples && samples[k].ground_z !== undefined) gz = Number(samples[k].ground_z);
        else gz = state.hydDyn.node_hyd[u].ground_elev + frac * (state.hydDyn.node_hyd[v].ground_elev - state.hydDyn.node_hyd[u].ground_elev);

        var pz = (k === 0)
          ? state.hydDyn.node_hyd[u].pipe_elev
          : (k === pts.length - 1 ? state.hydDyn.node_hyd[v].pipe_elev : (gz - coverM - phD.de / 2000.0));
        var hglD = (k === pts.length - 1) ? state.hydDyn.node_hyd[v].hgl : (phD.hgl_u - frac * phD.hw);
        var hglS = (k === pts.length - 1) ? state.hydSta.node_hyd[v].hgl : phS.hgl_u;

        out.push({
          station_m: sta,
          lx: lx,
          ly: ly,
          ground_elev: gz,
          pipe_elev: pz,
          hgl_dyn: hglD,
          hgl_sta: hglS,
          fh_dyn: hglD - pz,
          fh_sta: hglS - pz,
          node_idx: k === 0 ? u : (k === pts.length - 1 ? v : null),
          node_number: k === 0 ? nodes[u].node_number : (k === pts.length - 1 ? nodes[v].node_number : null)
        });
      }
      cumSta += cl;
    }
    state.profileSpatialPts = out;
  }

  function sampleProfileSpatial(sta) {
    var arr = state.profileSpatialPts;
    if (!arr || arr.length === 0) return null;
    if (sta <= arr[0].station_m || arr.length === 1) return Object.assign({}, arr[0]);
    var last = arr[arr.length - 1];
    if (sta >= last.station_m) return Object.assign({}, last);

    var lo = 0, hi = arr.length - 1;
    while (lo + 1 < hi) {
      var mid = (lo + hi) >> 1;
      if (arr[mid].station_m <= sta) lo = mid;
      else hi = mid;
    }
    var a = arr[lo], b = arr[hi];
    var span = Math.max(1e-9, b.station_m - a.station_m);
    var t = Math.max(0, Math.min(1, (sta - a.station_m) / span));

    var nearNodeNumber = null;
    var nearNodeIdx = null;
    if (a.node_number && Math.abs(sta - a.station_m) <= 6) {
      nearNodeNumber = a.node_number;
      nearNodeIdx = a.node_idx;
    } else if (b.node_number && Math.abs(b.station_m - sta) <= 6) {
      nearNodeNumber = b.node_number;
      nearNodeIdx = b.node_idx;
    }

    var pz = a.pipe_elev + t * (b.pipe_elev - a.pipe_elev);
    var hglD = a.hgl_dyn + t * (b.hgl_dyn - a.hgl_dyn);
    var hglS = a.hgl_sta + t * (b.hgl_sta - a.hgl_sta);
    return {
      station_m: sta,
      lx: a.lx + t * (b.lx - a.lx),
      ly: a.ly + t * (b.ly - a.ly),
      ground_elev: a.ground_elev + t * (b.ground_elev - a.ground_elev),
      pipe_elev: pz,
      hgl_dyn: hglD,
      hgl_sta: hglS,
      fh_dyn: hglD - pz,
      fh_sta: hglS - pz,
      node_idx: nearNodeIdx,
      node_number: nearNodeNumber
    };
  }

  function updateProfile3DCursor(kind, sample) {
    var marker = kind === "lock" ? gfx.profLockMarker : gfx.profHoverMarker;
    var tagEl = $(kind === "lock" ? "prof-lock-3d-tag" : "prof-cursor-3d-tag");
    if (!marker) return;

    if (!sample) {
      marker.group.visible = false;
      marker.sample = null;
      if (tagEl) tagEl.classList.add("hidden");
      return;
    }

    var zEx = state.zExag;
    var oZ = state.origin.z;
    var hglElev = state.condition === "dynamic" ? sample.hgl_dyn : sample.hgl_sta;
    var pipeLz = sample.pipe_elev - oZ + PIPE_VISUAL_Z_OFFSET;
    var groundLz = sample.ground_elev - oZ;
    var hglLz = Math.max(groundLz, hglElev - oZ) + 15.0;
    var botLz = Math.min(pipeLz, groundLz) - 2.0;

    var botPos = localToThree(sample.lx, sample.ly, botLz, zEx);
    var topPos = localToThree(sample.lx, sample.ly, hglLz, zEx);
    var pipePos = localToThree(sample.lx, sample.ly, pipeLz, zEx);
    var groundPos = localToThree(sample.lx, sample.ly, groundLz + 0.6, zEx);

    var rodH = Math.max(12.0, topPos.y - botPos.y);
    marker.rod.scale.set(1, rodH, 1);
    marker.rod.position.set(botPos.x, botPos.y + rodH * 0.5, botPos.z);
    marker.sphere.position.copy(pipePos);
    marker.ring.position.copy(groundPos);
    marker.topWorldPos.copy(topPos);
    marker.sample = sample;
    marker.group.visible = true;

    updateProfileCursorTags();
  }

  function updateProfileCursorTags() {
    if (!gfx.container || !gfx.camera) return;
    var w = gfx.container.clientWidth;
    var h = gfx.container.clientHeight;
    var pairs = [
      [gfx.profHoverMarker, $("prof-cursor-3d-tag"), false],
      [gfx.profLockMarker, $("prof-lock-3d-tag"), true]
    ];
    var proj = new THREE.Vector3();
    for (var i = 0; i < pairs.length; i++) {
      var mk = pairs[i][0];
      var el = pairs[i][1];
      var isLock = pairs[i][2];
      if (!el) continue;
      if (!mk || !mk.group.visible || !mk.sample) {
        el.classList.add("hidden");
        continue;
      }
      proj.copy(mk.topWorldPos).project(gfx.camera);
      if (proj.z < -1 || proj.z > 1) {
        el.classList.add("hidden");
        continue;
      }
      var sx = (proj.x * 0.5 + 0.5) * w;
      var sy = (-proj.y * 0.5 + 0.5) * h - 8;
      if (sx < 10 || sx > w - 10 || sy < 16 || sy > h - 10) {
        el.classList.add("hidden");
        continue;
      }
      var sp = mk.sample;
      var fhVal = state.condition === "dynamic" ? sp.fh_dyn : sp.fh_sta;
      var prefix = isLock ? "📌 " : "◈ ";
      var nodeTag = sp.node_number ? (" [" + sp.node_number + "]") : "";
      el.textContent = prefix + formatStation(sp.station_m) + nodeTag + " · 管心" + sp.pipe_elev.toFixed(1) + "m · 水头" + fhVal.toFixed(1) + "m";
      el.style.left = sx.toFixed(1) + "px";
      el.style.top = sy.toFixed(1) + "px";
      el.classList.remove("hidden");
    }
  }

  function populateLeafSelector() {
    var sel = $("leaf-selector");
    if (!sel || !state.bundle || !state.hydCurr) return;
    var leaves = (state.bundle.topology && state.bundle.topology.leaves) || [];
    var fhMin = Number(state.hydCurr.params.fh_min !== undefined ? state.hydCurr.params.fh_min : 16.0);
    var fhMax = Number(state.hydCurr.params.fh_max !== undefined ? state.hydCurr.params.fh_max : 40.0);

    var items = leaves.map(function (idx) {
      var nd = state.bundle.nodes[idx];
      var nh = state.hydCurr.node_hyd[idx];
      var inPi = state.nodeToInPipe[idx];
      var lineName = (inPi !== null && state.pipeByPi[inPi]) ? state.pipeByPi[inPi].line_name : "末端";
      return {
        idx: idx,
        node_number: nd.node_number,
        line_name: lineName,
        fh: nh.fh,
        hh: nh.hh
      };
    });

    // 按当前水头从低到高排序（最不利末端排第一位）
    items.sort(function (a, b) { return a.fh - b.fh; });

    var html = [];
    var targetInLeaves = items.some(function (it) { return it.idx === state.profileTargetIdx; });
    if (!targetInLeaves && state.profileTargetIdx !== null && state.bundle.nodes[state.profileTargetIdx]) {
      var curNd = state.bundle.nodes[state.profileTargetIdx];
      var curNh = state.hydCurr.node_hyd[state.profileTargetIdx];
      html.push(
        '<option value="" selected disabled>当前节点: ' + escHtml(curNd.node_number) +
        ' (' + curNh.fh.toFixed(1) + 'm · 非末端)</option>'
      );
    }
    for (var i = 0; i < items.length; i++) {
      var it = items[i];
      var icon = it.fh < 0 ? "🚨 " : (it.fh < fhMin ? "⚠ " : (it.fh > fhMax ? "● " : "✓ "));
      var label = icon + it.node_number + " · " + it.line_name + " · " + it.fh.toFixed(1) + "m · " + it.hh + "户";
      var selAttr = (it.idx === state.profileTargetIdx) ? " selected" : "";
      html.push('<option value="' + it.idx + '"' + selAttr + '>' + escHtml(label) + '</option>');
    }
    sel.innerHTML = html.join("");
  }

  // =========================================================================
  // 9. 下方 35%：联动 2D 高分屏工程纵断面图
  // =========================================================================
  function initProfileCanvas() {
    profView.canvas = $("profile-canvas");
    profView.ctx = profView.canvas.getContext("2d");

    profView.canvas.addEventListener("mousemove", function (ev) {
      var rect = profView.canvas.getBoundingClientRect();
      profView.hoverX = ev.clientX - rect.left;
      var pad = profView.pad;
      var plotW = Math.max(10, rect.width - pad.left - pad.right);
      if (profView.hoverX >= pad.left && profView.hoverX <= pad.left + plotW && state.profile) {
        var hSta = profView.minSta + ((profView.hoverX - pad.left) / plotW) * (profView.maxSta - profView.minSta);
        var sp = sampleProfileSpatial(hSta);
        state.profHoverSample = sp;
        updateProfile3DCursor("hover", sp);
      } else {
        state.profHoverSample = null;
        updateProfile3DCursor("hover", null);
      }
      renderProfileCanvas();
    });
    profView.canvas.addEventListener("mouseleave", function () {
      profView.hoverX = null;
      state.profHoverSample = null;
      updateProfile3DCursor("hover", null);
      $("profile-readout").classList.add("hidden");
      renderProfileCanvas();
    });
    profView.canvas.addEventListener("click", function (ev) {
      if (!state.profile || !state.profile.points.length) return;
      var rect = profView.canvas.getBoundingClientRect();
      var cx = ev.clientX - rect.left;
      var pad = profView.pad;
      var plotW = Math.max(10, rect.width - pad.left - pad.right);
      var sta = profView.minSta + Math.max(0, Math.min(1, (cx - pad.left) / plotW)) * (profView.maxSta - profView.minSta);

      // 锁定 3D 荧光金标线并平滑将 3D 相机对准该桩号位置
      var sp = sampleProfileSpatial(sta);
      if (sp) {
        state.profLockSample = sp;
        updateProfile3DCursor("lock", sp);
        var target3D = localToThree(sp.lx, sp.ly, sp.ground_elev - state.origin.z, state.zExag);
        flyCameraTo(target3D);
      }

      // 同时选中路径上最近节点（保持当前纵断面终点不变，方便沿线连续核查）
      var bestNode = null, bestD = Infinity;
      var pts = state.profile.points;
      for (var i = 0; i < pts.length; i++) {
        if (pts[i].is_node) {
          var d = Math.abs(pts[i].station_m - sta);
          if (d < bestD) { bestD = d; bestNode = pts[i].node_idx; }
        }
      }
      if (bestNode !== null) {
        state.selectedNodeIdx = bestNode;
        state.selectedPipePi = state.nodeToInPipe[bestNode];
        updateAll3DVisuals();
        renderEditorTab();
      }
      renderProfileCanvas();
    });
  }

  function renderProfileCanvas() {
    var prof = state.profile;
    var canvas = profView.canvas;
    var wrap = $("profile-canvas-wrap");
    if (!prof || !canvas || !wrap) return;

    var w = wrap.clientWidth || 800;
    var h = wrap.clientHeight || 200;
    var dpr = Math.min(window.devicePixelRatio || 1, 2);
    if (canvas.width !== Math.floor(w * dpr) || canvas.height !== Math.floor(h * dpr)) {
      canvas.width = Math.floor(w * dpr);
      canvas.height = Math.floor(h * dpr);
    }

    var ctx = profView.ctx;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, w, h);

    // 标题栏更新
    $("profile-title").textContent = "纵断面：" + prof.root_node_number + " → " + prof.target_node_number;
    $("profile-meta").textContent =
      "总长 " + prof.total_length_m.toFixed(1) + " m · " + prof.segment_count + "段 · 沿程水损 " +
      prof.total_hw_dyn_m.toFixed(2) + " m · 终点动/静水头 " +
      prof.target_fh_dyn_m.toFixed(2) + " / " + prof.target_fh_sta_m.toFixed(2) + " m";

    var pts = prof.points;
    if (!pts || pts.length < 2) return;

    var pad = profView.pad;
    var plotW = Math.max(20, w - pad.left - pad.right);
    var plotH = Math.max(20, h - pad.top - pad.bottom);

    var refHeadM = Number(state.curtainRefHeadM) || 0;
    var showRefHead = !!(state.layers.curtainRefHead && refHeadM > 0);

    var minSta = 0;
    var maxSta = Math.max(1.0, prof.total_length_m);
    var minElev = Infinity, maxElev = -Infinity;
    for (var i = 0; i < pts.length; i++) {
      var pt = pts[i];
      minElev = Math.min(minElev, pt.pipe_center_elev, pt.ground_elev, pt.hgl_dyn);
      maxElev = Math.max(maxElev, pt.ground_elev, pt.hgl_dyn, pt.hgl_sta);
      if (showRefHead) {
        maxElev = Math.max(maxElev, pt.pipe_center_elev + refHeadM);
      }
    }
    var margin = Math.max(5.0, (maxElev - minElev) * 0.1);
    minElev -= margin;
    maxElev += margin;

    profView.minSta = minSta;
    profView.maxSta = maxSta;
    profView.minElev = minElev;
    profView.maxElev = maxElev;

    function sx(sta) { return pad.left + ((sta - minSta) / (maxSta - minSta)) * plotW; }
    function sy(elev) { return pad.top + (1.0 - (elev - minElev) / (maxElev - minElev)) * plotH; }

    // 网格与坐标轴
    ctx.strokeStyle = "rgba(148, 163, 184, 0.12)";
    ctx.lineWidth = 1;
    ctx.fillStyle = "#94a3b8";
    ctx.font = "10px Consolas, Microsoft YaHei, sans-serif";

    var yTicks = 5;
    for (var yt = 0; yt <= yTicks; yt++) {
      var ev = minElev + (yt / yTicks) * (maxElev - minElev);
      var yy = sy(ev);
      ctx.beginPath();
      ctx.moveTo(pad.left, yy);
      ctx.lineTo(pad.left + plotW, yy);
      ctx.stroke();
      ctx.textAlign = "right";
      ctx.textBaseline = "middle";
      ctx.fillText(ev.toFixed(0) + "m", pad.left - 6, yy);
    }

    var xTicks = Math.min(8, Math.max(4, Math.floor(plotW / 110)));
    for (var xt = 0; xt <= xTicks; xt++) {
      var st = minSta + (xt / xTicks) * (maxSta - minSta);
      var xx = sx(st);
      ctx.beginPath();
      ctx.moveTo(xx, pad.top);
      ctx.lineTo(xx, pad.top + plotH);
      ctx.stroke();
      ctx.textAlign = "center";
      ctx.textBaseline = "top";
      ctx.fillText("K" + Math.floor(st / 1000) + "+" + (st % 1000).toFixed(0).padStart(3, "0"), xx, pad.top + plotH + 6);
    }

    // 1) 原地面线棕色填充
    ctx.beginPath();
    ctx.moveTo(sx(pts[0].station_m), pad.top + plotH);
    for (var g = 0; g < pts.length; g++) {
      ctx.lineTo(sx(pts[g].station_m), sy(pts[g].ground_elev));
    }
    ctx.lineTo(sx(pts[pts.length - 1].station_m), pad.top + plotH);
    ctx.closePath();
    ctx.fillStyle = "rgba(146, 102, 62, 0.24)";
    ctx.fill();

    ctx.beginPath();
    for (var g2 = 0; g2 < pts.length; g2++) {
      var gx = sx(pts[g2].station_m), gy = sy(pts[g2].ground_elev);
      if (g2 === 0) ctx.moveTo(gx, gy); else ctx.lineTo(gx, gy);
    }
    ctx.strokeStyle = "#b48356";
    ctx.lineWidth = 1.4;
    ctx.stroke();

    // 2) 管中心线（按动水压自由水头分段着色）
    ctx.lineWidth = 2.6;
    for (var pIdx = 0; pIdx < pts.length - 1; pIdx++) {
      var a = pts[pIdx], b = pts[pIdx + 1];
      ctx.beginPath();
      ctx.moveTo(sx(a.station_m), sy(a.pipe_center_elev));
      ctx.lineTo(sx(b.station_m), sy(b.pipe_center_elev));
      ctx.strokeStyle = colorForFh(0.5 * (a.fh_dyn + b.fh_dyn));
      ctx.stroke();
    }

    // 3) 静水压线 HGL（青紫色虚线）
    ctx.save();
    ctx.setLineDash([6, 4]);
    ctx.beginPath();
    for (var s = 0; s < pts.length; s++) {
      var pxS = sx(pts[s].station_m), pyS = sy(pts[s].hgl_sta);
      if (s === 0) ctx.moveTo(pxS, pyS); else ctx.lineTo(pxS, pyS);
    }
    ctx.strokeStyle = "#22d3ee";
    ctx.lineWidth = 1.5;
    ctx.stroke();
    ctx.restore();

    // 4) 动水压线 HGL（红色实线）
    ctx.beginPath();
    for (var d = 0; d < pts.length; d++) {
      var pxD = sx(pts[d].station_m), pyD = sy(pts[d].hgl_dyn);
      if (d === 0) ctx.moveTo(pxD, pyD); else ctx.lineTo(pxD, pyD);
    }
    ctx.strokeStyle = "#ef4444";
    ctx.lineWidth = 2.0;
    ctx.stroke();

    // 4.5) 幕墙水头参考线（与 3D 立体幕墙同步：管中心 + refHeadM，金橙色虚线 + 右端标注）
    if (showRefHead) {
      ctx.save();
      ctx.setLineDash([7, 4]);
      ctx.beginPath();
      for (var rf = 0; rf < pts.length; rf++) {
        var pxR = sx(pts[rf].station_m), pyR = sy(pts[rf].pipe_center_elev + refHeadM);
        if (rf === 0) ctx.moveTo(pxR, pyR); else ctx.lineTo(pxR, pyR);
      }
      ctx.strokeStyle = "#fbbf24";
      ctx.lineWidth = 1.8;
      ctx.stroke();
      ctx.restore();

      var lastPtR = pts[pts.length - 1];
      var refTagTxt = formatRefHeadNum(refHeadM) + "m 参考线";
      ctx.save();
      ctx.font = "bold 10px 'Microsoft YaHei', Consolas, sans-serif";
      var tw = ctx.measureText(refTagTxt).width;
      var rxEnd = sx(lastPtR.station_m);
      var ryEnd = sy(lastPtR.pipe_center_elev + refHeadM);
      var bx = Math.max(pad.left + 4, Math.min(pad.left + plotW - tw - 10, rxEnd - tw - 10));
      var by = Math.max(pad.top + 14, Math.min(pad.top + plotH - 12, ryEnd - 12));
      ctx.fillStyle = "rgba(28, 20, 6, 0.88)";
      ctx.strokeStyle = "#fbbf24";
      ctx.lineWidth = 1;
      ctx.fillRect(bx - 4, by - 9, tw + 8, 15);
      ctx.strokeRect(bx - 4, by - 9, tw + 8, 15);
      ctx.fillStyle = "#fef08a";
      ctx.textAlign = "left";
      ctx.textBaseline = "middle";
      ctx.fillText(refTagTxt, bx, by - 1);
      ctx.restore();
    }

    // 5) 标注起点、减压设施跌水、排气/排泥井、凸峰/深谷告警
    ctx.font = "10px Microsoft YaHei, sans-serif";
    for (var m = 0; m < pts.length; m++) {
      var pm = pts[m];
      var mx = sx(pm.station_m);
      if (pm.is_node && pm.prv_mode && pm.prv_mode !== "none" && pm.prv_side === "out") {
        var yH = sy(pm.hgl_dyn);
        ctx.fillStyle = "#fbbf24";
        ctx.beginPath();
        ctx.arc(mx, yH, 4, 0, Math.PI * 2);
        ctx.fill();
        ctx.textAlign = "left";
        ctx.fillText("▼ " + pm.node_number + " 减压(-" + pm.effective_drop_dyn.toFixed(1) + "m)", mx + 5, yH + 10);
      } else if (pm.is_node && pm.well_type && (pm.well_type.indexOf("排气") !== -1 || pm.well_type.indexOf("排泥") !== -1)) {
        var my = sy(pm.ground_elev);
        ctx.fillStyle = pm.well_type.indexOf("排气") !== -1 ? "#38bdf8" : "#f59e0b";
        ctx.fillRect(mx - 2.5, my - 6, 5, 5);
      }
      if (pm.hazard_flags && pm.hazard_flags.length > 0) {
        var hy = sy(pm.ground_elev);
        ctx.fillStyle = pm.hazard_flags[0].indexOf("凸峰") !== -1 ? "#f59e0b" : "#ef4444";
        ctx.beginPath();
        ctx.moveTo(mx, hy - 10);
        ctx.lineTo(mx - 4.5, hy - 2);
        ctx.lineTo(mx + 4.5, hy - 2);
        ctx.closePath();
        ctx.fill();
      }
      if (pm.is_node && pm.node_idx === state.selectedNodeIdx && pm.prv_side !== "in") {
        ctx.strokeStyle = "rgba(56, 189, 248, 0.7)";
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(mx, pad.top);
        ctx.lineTo(mx, pad.top + plotH);
        ctx.stroke();
      }
    }

    // 迷你图例（右上角）
    var legW = showRefHead ? 310 : 220;
    var legX = Math.max(pad.left + 6, pad.left + plotW - legW);
    var legY = pad.top + 8;
    ctx.font = "10px Microsoft YaHei, sans-serif";
    ctx.textAlign = "left";
    ctx.textBaseline = "alphabetic";
    ctx.fillStyle = "#ef4444"; ctx.fillRect(legX, legY - 3, 12, 2); ctx.fillStyle = "#cbd5e1"; ctx.fillText("动水压HGL", legX + 16, legY);
    ctx.fillStyle = "#22d3ee"; ctx.fillRect(legX + 78, legY - 3, 12, 2); ctx.fillStyle = "#cbd5e1"; ctx.fillText("静水压HGL", legX + 94, legY);
    ctx.fillStyle = "#b48356"; ctx.fillRect(legX + 156, legY - 3, 12, 2); ctx.fillStyle = "#cbd5e1"; ctx.fillText("地面线", legX + 172, legY);
    if (showRefHead) {
      ctx.fillStyle = "#fbbf24";
      ctx.fillRect(legX + 214, legY - 3, 5, 2);
      ctx.fillRect(legX + 221, legY - 3, 5, 2);
      ctx.fillStyle = "#fef08a";
      ctx.fillText(formatRefHeadNum(refHeadM) + "m参考线", legX + 230, legY);
    }

    // 6) 点击锁定荧光金标线（持久显示）
    if (state.profLockSample) {
      var lx2d = sx(state.profLockSample.station_m);
      ctx.save();
      ctx.strokeStyle = "#fbbf24";
      ctx.lineWidth = 1.8;
      ctx.beginPath();
      ctx.moveTo(lx2d, pad.top);
      ctx.lineTo(lx2d, pad.top + plotH);
      ctx.stroke();
      ctx.fillStyle = "#fbbf24";
      ctx.beginPath();
      ctx.arc(lx2d, sy(state.profLockSample.pipe_elev), 4.2, 0, Math.PI * 2);
      ctx.fill();
      ctx.restore();
    }

    // 7) 悬停荧光青十字游标与精确读数（同步驱动 3D 联动标线）
    if (profView.hoverX !== null && profView.hoverX >= pad.left && profView.hoverX <= pad.left + plotW) {
      var hSta = minSta + ((profView.hoverX - pad.left) / plotW) * (maxSta - minSta);
      var nearest = pts[0], minDist = Infinity;
      for (var k = 0; k < pts.length; k++) {
        var dd = Math.abs(pts[k].station_m - hSta);
        if (dd < minDist) { minDist = dd; nearest = pts[k]; }
      }
      var nx = sx(hSta);
      ctx.save();
      ctx.setLineDash([4, 3]);
      ctx.strokeStyle = "#00f5ff";
      ctx.lineWidth = 1.4;
      ctx.beginPath();
      ctx.moveTo(nx, pad.top);
      ctx.lineTo(nx, pad.top + plotH);
      ctx.stroke();
      ctx.restore();

      var spH = state.profHoverSample;
      ctx.fillStyle = "#00f5ff";
      ctx.beginPath();
      ctx.arc(nx, sy(spH ? spH.hgl_dyn : nearest.hgl_dyn), 4.0, 0, Math.PI * 2);
      ctx.fill();
      ctx.beginPath();
      ctx.arc(nx, sy(spH ? spH.pipe_elev : nearest.pipe_center_elev), 3.6, 0, Math.PI * 2);
      ctx.fill();

      var rd = $("profile-readout");
      var showSta = spH ? spH.station_m : nearest.station_m;
      var showGz = spH ? spH.ground_elev : nearest.ground_elev;
      var showPz = spH ? spH.pipe_elev : nearest.pipe_center_elev;
      var showFhD = spH ? spH.fh_dyn : nearest.fh_dyn;
      var showFhS = spH ? spH.fh_sta : nearest.fh_sta;
      var showNn = (spH && spH.node_number) ? spH.node_number : nearest.node_number;
      rd.textContent =
        "桩号 " + formatStation(showSta) + " (" + showSta.toFixed(1) + "m)" +
        (showNn ? (" [" + showNn + "]") : "") +
        " | 地面 " + showGz.toFixed(2) + "m" +
        " | 管心 " + showPz.toFixed(2) + "m" +
        " | 动/静水头 " + showFhD.toFixed(2) + " / " + showFhS.toFixed(2) + "m" +
        " | De" + nearest.de + " " + nearest.sdr_dyn;
      rd.classList.remove("hidden");
    }

    // 同步刷新 Top 5 瓶颈列表
    renderBottleneckTable();
  }

  function renderBottleneckTable() {
    var box = $("bottleneck-body");
    if (!box || !state.profile) return;
    var bps = state.profile.bottleneck_pipes || [];
    if (!bps.length) {
      box.innerHTML = '<div class="muted-text">当前路径无有效管段（长度 &gt; 0.1m）</div>';
      return;
    }
    var rows = bps.map(function (b, idx) {
      var unitHw = (b.unit_hw_m_per_m !== undefined && b.unit_hw_m_per_m !== null)
        ? Number(b.unit_hw_m_per_m)
        : (b.center_len > 0.1 ? (b.hw / b.center_len) : 0);
      var permille = unitHw * 1000.0;
      return '<tr class="clickable" data-pi="' + b.pi + '">' +
        '<td>#' + (idx + 1) + '</td>' +
        '<td>' + escHtml(b.u_node) + '→' + escHtml(b.v_node) + '</td>' +
        '<td>De' + b.de + '</td>' +
        '<td>' + b.center_len.toFixed(1) + 'm</td>' +
        '<td>' + b.vel.toFixed(3) + '</td>' +
        '<td class="val-pos"><strong>' + unitHw.toFixed(4) + ' m/m (' + permille.toFixed(1) + '‰)</strong></td>' +
        '<td>' + b.hw.toFixed(3) + 'm (' + b.hw_share_pct.toFixed(1) + '%)</td>' +
        '</tr>';
    }).join("");
    box.innerHTML =
      '<table class="data-table"><thead><tr><th>#</th><th>管段</th><th>管径</th><th>长度</th><th>流速(m/s)</th><th>每延米水损</th><th>总水损(占比)</th></tr></thead>' +
      '<tbody>' + rows + '</tbody></table>';
    box.querySelectorAll("tr.clickable").forEach(function (tr) {
      tr.addEventListener("click", function () {
        selectPipe(Number(tr.dataset.pi), true);
      });
    });
  }

  // =========================================================================
  // 10. 右侧 4 个标签页渲染
  // =========================================================================
  function renderAttributionTab() {
    var attr = state.attribution;
    if (!attr) return;
    var emptyEl = $("attr-empty-state");
    var activeEl = $("attr-active-state");

    if (attr.group_count === 0) {
      emptyEl.classList.remove("hidden");
      activeEl.classList.add("hidden");
      renderSensitivityTable();
      return;
    }

    emptyEl.classList.add("hidden");
    activeEl.classList.remove("hidden");

    // 算法徽章
    var methodLabel = attr.method === "exact_shapley"
      ? ("精确 2^" + attr.group_count + " Shapley · 误差 " + attr.max_efficiency_err.toExponential(1))
      : ("Aumann-Shapley (G=" + attr.group_count + ") · 误差 " + attr.max_efficiency_err.toExponential(1));
    $("attr-method-badge").textContent = methodLabel;

    // 汇总卡片
    var layerKey = $("attr-zone-layer").value || "pressure_zones";
    var zImp = attr.zone_impact[layerKey] || [];
    var affZoneCnt = zImp.filter(function (z) { return z.affected_node_count > 0; }).length;
    var affHhTot = 0, maxAbsDfh = 0, upAdd = 0, upRes = 0, opAdd = 0, opRes = 0;
    var nKeys = Object.keys(attr.node_attribution);
    for (var i = 0; i < nKeys.length; i++) {
      var na = attr.node_attribution[nKeys[i]];
      if (Math.abs(na.delta_fh) > maxAbsDfh) maxAbsDfh = Math.abs(na.delta_fh);
      if (Math.abs(na.delta_fh) > 0.01) affHhTot += state.hydCurr.node_hyd[na.node_idx].hh;
    }
    var pzList = attr.zone_impact.pressure_zones || [];
    pzList.forEach(function (z) {
      upAdd += z.underpressure_added_hh; upRes += z.underpressure_resolved_hh;
      opAdd += z.overpressure_added_hh; opRes += z.overpressure_resolved_hh;
    });

    $("attr-summary-grid").innerHTML =
      '<div class="stat-box"><div class="stat-k">受影响片区</div><div class="stat-v">' + affZoneCnt + ' / ' + zImp.length + '</div></div>' +
      '<div class="stat-box"><div class="stat-k">受影响户数</div><div class="stat-v">' + affHhTot + ' 户</div></div>' +
      '<div class="stat-box"><div class="stat-k">最大 |Δfh|</div><div class="stat-v">' + maxAbsDfh.toFixed(2) + ' m</div></div>' +
      '<div class="stat-box"><div class="stat-k">欠压户数变化</div><div class="stat-v">+' + upAdd + ' / -' + upRes + '</div></div>' +
      '<div class="stat-box"><div class="stat-k">超压户数变化</div><div class="stat-v">+' + opAdd + ' / -' + opRes + '</div></div>' +
      '<div class="stat-box"><div class="stat-k">改动组数</div><div class="stat-v">' + attr.group_count + ' 组</div></div>';

    var fl = attr.state_flips;
    $("attr-flip-pills").innerHTML =
      '<span class="mini-tag ' + (fl.sdr_flips.length ? "tag-warn" : "") + '">SDR跳档: ' + fl.sdr_flips.length + '管</span>' +
      '<span class="mini-tag ' + (fl.prv_flips.length ? "tag-info" : "") + '">减压阀状态翻转: ' + fl.prv_flips.length + '处</span>' +
      '<span class="mini-tag ' + (fl.pressure_flips.length ? "tag-danger" : "tag-ok") + '">压力达标翻转: ' + fl.pressure_flips.length + '点</span>';

    // 改动组贡献拆解表
    var grpStats = attr.change_groups.map(function (g) {
      var directMax = 0, indirectMax = 0, affNodes = 0, affHh = 0;
      for (var j = 0; j < nKeys.length; j++) {
        var na = attr.node_attribution[nKeys[j]];
        var c = na.contributions.find(function (x) { return x.group_id === g.id; });
        if (c && Math.abs(c.delta_fh) > 0.01) {
          affNodes++;
          affHh += state.hydCurr.node_hyd[na.node_idx].hh;
          if (c.impact_type === "direct" && Math.abs(c.delta_fh) > Math.abs(directMax)) directMax = c.delta_fh;
          if (c.impact_type === "indirect" && Math.abs(c.delta_fh) > Math.abs(indirectMax)) indirectMax = c.delta_fh;
        }
      }
      return { g: g, directMax: directMax, indirectMax: indirectMax, affNodes: affNodes, affHh: affHh };
    });

    $("attr-groups-table").innerHTML =
      '<table class="data-table"><thead><tr><th>改动源</th><th>影响户/点</th><th>直接最大Δfh</th><th>间接耦合Δfh</th></tr></thead><tbody>' +
      grpStats.map(function (s) {
        var dCls = s.directMax > 0.01 ? "val-pos" : (s.directMax < -0.01 ? "val-neg" : "val-zero");
        var iCls = s.indirectMax > 0.01 ? "val-pos" : (s.indirectMax < -0.01 ? "val-neg" : "val-zero");
        return '<tr class="clickable" data-src="' + s.g.source_node_idx + '">' +
          '<td>' + escHtml(s.g.label) + '</td>' +
          '<td>' + s.affHh + '户/' + s.affNodes + '点</td>' +
          '<td class="' + dCls + '">' + (s.directMax >= 0 ? "+" : "") + s.directMax.toFixed(2) + 'm</td>' +
          '<td class="' + iCls + '">' + (Math.abs(s.indirectMax) > 0.005 ? ((s.indirectMax >= 0 ? "+" : "") + s.indirectMax.toFixed(2) + "m") : "-") + '</td>' +
          '</tr>';
      }).join("") +
      '</tbody></table>';

    $("attr-groups-table").querySelectorAll("tr.clickable").forEach(function (tr) {
      tr.addEventListener("click", function () {
        selectNode(Number(tr.dataset.src), true);
      });
    });

    // 片区影响明细表
    var sortedZ = zImp.slice().sort(function (a, b) { return b.max_abs_delta_fh - a.max_abs_delta_fh; });
    if (!sortedZ.length) {
      $("attr-zones-table").innerHTML = '<div class="muted-text">当前图层暂无片区（可在【片区管理】导入自定义片区）</div>';
    } else {
      $("attr-zones-table").innerHTML =
        '<table class="data-table"><thead><tr><th>片区</th><th>影响/总户</th><th>均/最大Δfh</th><th>主导因素</th></tr></thead><tbody>' +
        sortedZ.map(function (z) {
          var cls = z.avg_delta_fh > 0.01 ? "val-pos" : (z.avg_delta_fh < -0.01 ? "val-neg" : "val-zero");
          var itTag = z.dominant_impact_type === "direct" ? "直接" : (z.dominant_impact_type === "indirect" ? "间接" : (z.dominant_impact_type === "mixed" ? "混合" : "-"));
          var maxSigned = Math.abs(z.max_delta_fh) >= Math.abs(z.min_delta_fh) ? z.max_delta_fh : z.min_delta_fh;
          return '<tr class="clickable" data-zid="' + escHtml(z.zone_id) + '" data-layer="' + escHtml(layerKey) + '">' +
            '<td><strong>' + escHtml(z.zone_name) + '</strong></td>' +
            '<td>' + z.affected_hh + '/' + z.total_hh + '户</td>' +
            '<td class="' + cls + '">' + z.avg_delta_fh.toFixed(2) + ' / ' + (maxSigned >= 0 ? "+" : "") + maxSigned.toFixed(2) + 'm</td>' +
            '<td>' + (z.dominant_source_node_number ? (escHtml(z.dominant_source_node_number) + ' (' + itTag + ')') : "-") + '</td>' +
            '</tr>';
        }).join("") +
        '</tbody></table>';

      $("attr-zones-table").querySelectorAll("tr.clickable").forEach(function (tr) {
        tr.addEventListener("click", function () {
          focusAndHighlightZone(tr.dataset.zid, tr.dataset.layer);
        });
      });
    }

    // 离散状态翻转明细
    var flipHtml = [];
    fl.prv_flips.forEach(function (pf) {
      flipHtml.push('<div class="edit-item"><span>[PRV] ' + escHtml(pf.node_number) + ': ' + escHtml(pf.from_status) + ' → <strong>' + escHtml(pf.to_status) + '</strong> (-' + pf.effective_drop.toFixed(1) + 'm)</span></div>');
    });
    fl.sdr_flips.slice(0, 15).forEach(function (sf) {
      flipHtml.push('<div class="edit-item"><span>[SDR] ' + escHtml(sf.u_node) + '→' + escHtml(sf.v_node) + ': ' + escHtml(sf.from_sdr) + ' → <strong>' + escHtml(sf.to_sdr) + '</strong></span></div>');
    });
    if (fl.sdr_flips.length > 15) {
      flipHtml.push('<div class="muted-text">… 其余 ' + (fl.sdr_flips.length - 15) + ' 条 SDR 跳档管段已折叠</div>');
    }
    fl.pressure_flips.slice(0, 15).forEach(function (pr) {
      flipHtml.push('<div class="edit-item"><span>[压限] ' + escHtml(pr.node_number) + ' (' + pr.hh + '户): ' + escHtml(pr.flips.join("、")) + '</span></div>');
    });
    if (fl.pressure_flips.length > 15) {
      flipHtml.push('<div class="muted-text">… 其余 ' + (fl.pressure_flips.length - 15) + ' 个压限翻转节点已折叠</div>');
    }
    $("attr-flips-detail").innerHTML = flipHtml.length ? flipHtml.join("") : '<div class="muted-text">无离散状态翻转（仅连续水头变化）</div>';
  }

  function renderSensitivityTable() {
    var wrap = $("sensitivity-table-wrap");
    if (!state.sensitivityRes) {
      wrap.classList.add("hidden");
      return;
    }
    var sens = state.sensitivityRes;
    var list = Object.keys(sens.nodes).map(function (k) { return sens.nodes[k]; })
      .filter(function (n) { return Math.abs(n.dh_dhh_m_per_hh) > 1e-6; })
      .sort(function (a, b) { return a.dh_dhh_m_per_hh - b.dh_dhh_m_per_hh; })
      .slice(0, 12);

    wrap.classList.remove("hidden");
    wrap.innerHTML =
      '<div class="muted-text">源节点 <strong>' + escHtml(sens.source_node_number) + '</strong> 每增加 1 户影响 ' + sens.affected_node_count + ' 个节点，最大压降梯度 ' + sens.min_dh_dhh_m_per_hh.toFixed(4) + ' m/户：</div>' +
      '<table class="data-table mt-4"><thead><tr><th>节点</th><th>关系</th><th>∂h/∂户 (m/户)</th><th>∂h/∂Q</th></tr></thead><tbody>' +
      list.map(function (n) {
        var relZh = n.relation === "self" ? "自身" : (n.relation === "downstream_direct" ? "下游" : (n.relation === "upstream_path" ? "上游干管" : "并联耦合"));
        return '<tr class="clickable" data-ni="' + n.node_idx + '">' +
          '<td>' + escHtml(n.node_number) + '</td>' +
          '<td>' + relZh + '</td>' +
          '<td class="val-neg">' + n.dh_dhh_m_per_hh.toFixed(4) + '</td>' +
          '<td>' + n.dh_dq_m_per_ls.toFixed(2) + '</td>' +
          '</tr>';
      }).join("") +
      '</tbody></table>';
    wrap.querySelectorAll("tr.clickable").forEach(function (tr) {
      tr.addEventListener("click", function () { selectNode(Number(tr.dataset.ni), true); });
    });
  }

  function renderEditorTab() {
    // 1) 选中节点卡片
    var ni = state.selectedNodeIdx;
    if (ni !== null && state.bundle.nodes[ni]) {
      var nd = state.bundle.nodes[ni];
      var nhD = state.hydDyn.node_hyd[ni];
      var nhS = state.hydSta.node_hyd[ni];
      $("ed-node-title").textContent = nd.node_number + " (#" + ni + ")";
      $("ed-node-well").textContent = nd.well_type;
      $("ed-node-kv").innerHTML =
        '<div class="kv-row"><span>地面高程</span><strong>' + nhD.ground_elev.toFixed(3) + ' m</strong></div>' +
        '<div class="kv-row"><span>管中心高程</span><strong>' + nhD.pipe_elev.toFixed(3) + ' m</strong></div>' +
        '<div class="kv-row"><span>动水自由水头</span><strong>' + nhD.fh.toFixed(2) + ' m</strong></div>' +
        '<div class="kv-row"><span>静水自由水头</span><strong>' + nhS.fh.toFixed(2) + ' m</strong></div>' +
        '<div class="kv-row"><span>动水标高 HGL</span><strong>' + nhD.hgl.toFixed(2) + ' m</strong></div>' +
        '<div class="kv-row"><span>下游总户数</span><strong>' + nhD.sub_hh + ' 户</strong></div>';

      // PRV 控件回填
      var prvSpec = state.scenario.node_prvs[ni] || state.scenario.node_prvs[String(ni)] || { mode: "none", value: 30 };
      $("ed-prv-mode").value = prvSpec.mode || "none";
      $("ed-prv-val").value = prvSpec.mode === "none" ? 30 : prvSpec.value;
      updatePrvValLabel();
      var stTag = $("ed-prv-status-tag");
      stTag.textContent = state.hydCurr.node_hyd[ni].prv_status;
      stTag.className = "mini-tag " + (state.hydCurr.node_hyd[ni].prv_active ? "tag-ok" : "");
      $("ed-prv-readout").textContent =
        "当前工况入口 " + state.hydCurr.node_hyd[ni].fh_in.toFixed(2) + "m → 出口 " +
        state.hydCurr.node_hyd[ni].fh.toFixed(2) + "m（实际压降 " +
        state.hydCurr.node_hyd[ni].effective_drop.toFixed(2) + "m）";

      $("ed-node-hh").value = nhD.hh;

      // 严格仅阀门井节点显示阀门启闭水锤操作入口
      var whCard = $("ed-node-wh-valve-card");
      var whNonNote = $("ed-node-wh-nonvalve-note");
      if (whCard && whNonNote) {
        if (isValveWellNode(nd)) {
          whCard.classList.remove("hidden");
          whNonNote.classList.add("hidden");
          var vwRec = state.whValveMap[ni];
          var upIdx = vwRec ? vwRec.upstream_valve_idx : null;
          var downCnt = vwRec ? vwRec.downstream_valve_idxs.length : 0;
          var upLabel = upIdx !== null && state.bundle.nodes[upIdx]
            ? state.bundle.nodes[upIdx].node_number
            : "无（最上游起点阀门井）";
          $("ed-node-wh-meta").textContent =
            "最近上游阀门井：" + upLabel + " · 下游可达阀门井：" + downCnt + " 座";
          var btnAsValve = $("btn-node-set-wh-valve");
          var btnAsUp = $("btn-node-set-wh-up");
          if (btnAsValve) {
            btnAsValve.disabled = (upIdx === null);
            btnAsValve.title = upIdx === null
              ? "该节点为最上游起点阀门井，仅可设为水锤段起点"
              : ("将 " + upLabel + " → " + nd.node_number + " 设为当前水锤段并立即运行 MOC");
          }
          if (btnAsUp) {
            btnAsUp.disabled = (downCnt === 0);
            btnAsUp.title = downCnt === 0
              ? "该阀门井下游无其他拓扑可达阀门井"
              : ("将 " + nd.node_number + " 设为水锤段上游起点");
          }
        } else {
          whCard.classList.add("hidden");
          whNonNote.classList.remove("hidden");
        }
      }
    }

    // 2) 选中管段卡片
    var pi = state.selectedPipePi;
    if (pi !== null && state.pipeByPi[pi]) {
      var pm = state.pipeByPi[pi];
      var ph = state.hydCurr.pipe_hyd[pi];
      var uNn = state.bundle.nodes[pm.u_dir].node_number;
      var vNn = state.bundle.nodes[pm.v_dir].node_number;
      $("ed-pipe-title").textContent = uNn + " → " + vNn;
      $("ed-pipe-line").textContent = pm.line_name + " (pi=" + pi + ")";
      $("ed-pipe-kv").innerHTML =
        '<div class="kv-row"><span>管长</span><strong>' + ph.center_len.toFixed(2) + ' m</strong></div>' +
        '<div class="kv-row"><span>流量 Q</span><strong>' + ph.q_ls.toFixed(4) + ' L/s</strong></div>' +
        '<div class="kv-row"><span>流速 v</span><strong>' + ph.vel.toFixed(3) + ' m/s (' + escHtml(ph.vel_status) + ')</strong></div>' +
        '<div class="kv-row"><span>总水损 hw</span><strong>' + ph.hw.toFixed(3) + ' m</strong></div>' +
        '<div class="kv-row"><span>当前 SDR/壁厚</span><strong>' + escHtml(ph.sdr) + ' / ' + ph.wall + 'mm</strong></div>' +
        '<div class="kv-row"><span>内径 Di</span><strong>' + ph.di_mm.toFixed(1) + ' mm</strong></div>';

      $("ed-pipe-de").value = String(ph.de);
      var ov = state.scenario.pipe_overrides[pi] || state.scenario.pipe_overrides[String(pi)] || {};
      $("ed-pipe-sdr").value = ov.sdr_manual || "";
      $("chk-pipe-wh-sel").checked = state.whManualPipes.has(pi);
    }

    // 3) 当前改动清单（支持单条撤销）
    var listEl = $("active-edits-list");
    var groups = state.attribution ? state.attribution.change_groups : [];
    if (!groups.length) {
      listEl.innerHTML = '<div class="muted-text">暂无参数改动（当前为 V2 基准状态）</div>';
    } else {
      listEl.innerHTML = groups.map(function (g) {
        return '<div class="edit-item">' +
          '<span>' + escHtml(g.label) + '</span>' +
          '<button class="btn btn-sm" data-undo-id="' + escHtml(g.id) + '" title="撤销此项改动">撤销</button>' +
          '</div>';
      }).join("");
      listEl.querySelectorAll("button[data-undo-id]").forEach(function (btn) {
        btn.addEventListener("click", function () { undoChangeGroup(btn.dataset.undoId); });
      });
    }
  }

  function undoChangeGroup(gid) {
    var parts = gid.split(":");
    var kind = parts[0];
    var key = parts.slice(1).join(":");
    if (kind === "global") {
      delete state.scenario.global_params[key];
      populateGlobalParamInputs();
    } else if (kind === "pipe_de") {
      var pi = Number(key);
      if (state.scenario.pipe_overrides[pi]) {
        delete state.scenario.pipe_overrides[pi].de;
        if (!state.scenario.pipe_overrides[pi].sdr_manual) delete state.scenario.pipe_overrides[pi];
      }
    } else if (kind === "pipe_sdr") {
      var pi2 = Number(key);
      if (state.scenario.pipe_overrides[pi2]) {
        delete state.scenario.pipe_overrides[pi2].sdr_manual;
        if (state.scenario.pipe_overrides[pi2].de === undefined) delete state.scenario.pipe_overrides[pi2];
      }
    } else if (kind === "node_prv") {
      delete state.scenario.node_prvs[Number(key)];
      delete state.scenario.node_prvs[key];
    } else if (kind === "node_hh") {
      delete state.scenario.node_hh_overrides[Number(key)];
      delete state.scenario.node_hh_overrides[key];
    }
    recomputeAll(false);
    showToast("已撤销改动：" + gid, "success");
  }

  function renderZonesTab() {
    var layer = state.activeZoneLayerTab;
    var zList = (state.zones && state.zones[layer]) || [];
    var wrap = $("zones-list-wrap");
    if (!zList.length) {
      wrap.innerHTML = '<div class="muted-text">当前分类暂无片区数据' + (layer === "custom_zones" ? "，请在下方上传 .dxf 或 .json 多边形文件导入。" : "") + '</div>';
      return;
    }

    wrap.innerHTML = zList.map(function (z) {
      var fhs = z.node_idxs.map(function (ni) { return state.hydCurr.node_hyd[ni].fh; });
      var minF = fhs.length ? Math.min.apply(null, fhs) : 0;
      var maxF = fhs.length ? Math.max.apply(null, fhs) : 0;
      var isHl = state.highlightedZoneIds.has(z.zone_id);
      var extra = z.prv_mode && z.prv_mode !== "none" ? (" · " + z.prv_status) : "";
      return '<div class="zone-row ' + (isHl ? "highlighted" : "") + '">' +
        '<div class="zone-row-top">' +
        '<input type="checkbox" class="zone-hl-chk" data-zid="' + escHtml(z.zone_id) + '" ' + (isHl ? "checked" : "") + ' title="在3D视图中高亮筛选该片区" />' +
        '<input type="text" class="zone-name-input" data-zid="' + escHtml(z.zone_id) + '" value="' + escHtml(z.name) + '" title="直接编辑片区中文名称" />' +
        '<button class="btn btn-sm zone-focus-btn" data-zid="' + escHtml(z.zone_id) + '">定位</button>' +
        '</div>' +
        '<div class="zone-row-meta">' +
        '<span>' + z.node_idxs.length + '节点 · ' + z.total_hh + '户' + escHtml(extra) + '</span>' +
        '<span>水头 ' + minF.toFixed(1) + '~' + maxF.toFixed(1) + 'm</span>' +
        '</div>' +
        '</div>';
    }).join("");

    wrap.querySelectorAll(".zone-hl-chk").forEach(function (chk) {
      chk.addEventListener("change", function () {
        if (chk.checked) state.highlightedZoneIds.add(chk.dataset.zid);
        else state.highlightedZoneIds.delete(chk.dataset.zid);
        updateAll3DVisuals();
        renderZonesTab();
      });
    });

    wrap.querySelectorAll(".zone-name-input").forEach(function (inp) {
      inp.addEventListener("change", function () {
        var newName = inp.value.trim();
        if (newName) state.scenario.zone_names[inp.dataset.zid] = newName;
        else delete state.scenario.zone_names[inp.dataset.zid];
        state.zones = Solver.computeZones(state.bundle, state.scenario, state.hydCurr);
        state.attribution = Solver.computeAttribution(state.bundle, state.scenario, state.condition, state.mode);
        renderAttributionTab();
        updateSaveButtonUI();
        showToast("片区名称已更新为：" + (newName || "默认名称"), "success");
      });
    });

    wrap.querySelectorAll(".zone-focus-btn").forEach(function (btn) {
      btn.addEventListener("click", function () {
        focusAndHighlightZone(btn.dataset.zid, layer);
      });
    });
  }

  function focusAndHighlightZone(zid, layerKey) {
    var list = (state.zones && state.zones[layerKey]) || [];
    var z = list.find(function (item) { return item.zone_id === zid; });
    if (!z) return;
    state.highlightedZoneIds.clear();
    state.highlightedZoneIds.add(zid);
    updateAll3DVisuals();
    renderZonesTab();
    focusOnNodesBox(z.node_idxs);
  }

  function renderWaterHammerTab() {
    var wh = state.whRes;
    if (!wh) return;
    var s = wh.summary;
    $("wh-sel-cnt").textContent = String(state.whManualPipes.size);

    $("wh-summary-grid").innerHTML =
      '<div class="stat-box"><div class="stat-k">波速范围 a</div><div class="stat-v">' + s.wave_speed_min_ms.toFixed(0) + '~' + s.wave_speed_max_ms.toFixed(0) + ' m/s</div></div>' +
      '<div class="stat-box"><div class="stat-k">最大升压 ΔH_J</div><div class="stat-v">' + s.max_delta_h_j_m.toFixed(1) + ' m</div></div>' +
      '<div class="stat-box"><div class="stat-k">总相长 Σ2L/a</div><div class="stat-v">' + s.sum_phase_time_s.toFixed(1) + ' s</div></div>' +
      '<div class="stat-box"><div class="stat-k">高风险管段</div><div class="stat-v" style="color:' + (s.high_risk_count ? "#fca5a5" : "#6ee7b7") + '">' + s.high_risk_count + ' 段</div></div>' +
      '<div class="stat-box"><div class="stat-k">中风险管段</div><div class="stat-v" style="color:#fcd34d">' + s.mid_risk_count + ' 段</div></div>' +
      '<div class="stat-box"><div class="stat-k">低风险管段</div><div class="stat-v" style="color:#6ee7b7">' + s.low_risk_count + ' 段</div></div>';

    var top = wh.top_risk_pipes || [];
    if (!top.length) {
      $("wh-risk-table").innerHTML = '<div class="muted-text">当前范围内无管段</div>';
      return;
    }

    $("wh-risk-table").innerHTML =
      '<table class="data-table"><thead><tr><th>管段</th><th>a(m/s)</th><th>ΔH_J</th><th>H_max(%PN)</th><th>等级</th></tr></thead><tbody>' +
      top.map(function (r) {
        var rCls = r.risk_level === "高风险" ? "tag-danger" : (r.risk_level === "中风险" ? "tag-warn" : "tag-ok");
        var pnSub = r.h_max_m < 0
          ? '<span class="val-neg">负压</span>'
          : ('<span class="muted-text">' + Math.max(0, r.pn_utilization_pct).toFixed(0) + '% PN</span>');
        return '<tr class="clickable" data-pi="' + r.pi + '" title="相长 2L/a = ' + r.phase_time_s + 's; ' + escHtml(r.risk_reasons.join("; ")) + '">' +
          '<td>' + escHtml(r.u_node) + '→' + escHtml(r.v_node) + '<br><span class="muted-text">De' + r.de_mm + ' ' + r.sdr + '</span></td>' +
          '<td>' + r.wave_speed_ms.toFixed(0) + '</td>' +
          '<td>+' + r.delta_h_joukowsky_m.toFixed(1) + 'm</td>' +
          '<td>' + r.h_max_m.toFixed(1) + 'm<br>' + pnSub + '</td>' +
          '<td><span class="mini-tag ' + rCls + '">' + escHtml(r.risk_level) + '</span></td>' +
          '</tr>';
      }).join("") +
      '</tbody></table>';

    $("wh-risk-table").querySelectorAll("tr.clickable").forEach(function (tr) {
      tr.addEventListener("click", function () {
        selectPipe(Number(tr.dataset.pi), true);
      });
    });
  }

  function populateHazardPopover() {
    var audit = (state.bundle.terrain && state.bundle.terrain.spatial_audit) || { crests: [], troughs: [] };
    var items = (audit.crests || []).concat(audit.troughs || []);
    $("hazard-list-body").innerHTML = items.map(function (h) {
      var isCrest = h.hazard_type === "crest";
      return '<div class="hp-row" data-pi="' + h.pi + '">' +
        '<span><span class="mini-tag ' + (isCrest ? "tag-warn" : "tag-danger") + '">' + (isCrest ? "凸峰" : "深谷") + '</span> ' +
        escHtml(h.u_node) + '→' + escHtml(h.v_node) + ' (' + escHtml(h.line_name) + ')</span>' +
        '<strong>' + (isCrest ? ("+" + h.excess_m + "m") : ("-" + h.depth_m + "m")) + '</strong>' +
        '</div>';
    }).join("");
    $("hazard-list-body").querySelectorAll(".hp-row").forEach(function (row) {
      row.addEventListener("click", function () {
        selectPipe(Number(row.dataset.pi), true);
        $("hazard-popover").classList.add("hidden");
      });
    });
  }

  function updatePrvValLabel() {
    var m = $("ed-prv-mode").value;
    var lbl = $("ed-prv-val-label");
    var inp = $("ed-prv-val");
    if (m === "fixed_outlet") { lbl.textContent = "出口自由水头 (m)"; inp.disabled = false; }
    else if (m === "fixed_drop") { lbl.textContent = "固定压降 ΔH (m)"; inp.disabled = false; }
    else if (m === "break_tank") { lbl.textContent = "水面距地高 (m)"; inp.disabled = false; }
    else { lbl.textContent = "设定值 (m)"; inp.disabled = true; }
  }

  // =========================================================================
  // 11. 导出与后端 REST API 交互
  // =========================================================================
  async function postBackendDownload(url, payload, fallbackFilename, successMsg) {
    if (!BACKEND_AVAILABLE) {
      showToast("请在本地工作台模式下使用此功能", "warn");
      return;
    }
    try {
      showToast("正在处理导出请求，请稍候...", "");
      var resp = await fetch(url, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload)
      });
      if (!resp.ok) {
        var errText = await resp.text();
        try {
          var ej = JSON.parse(errText);
          throw new Error(ej.error || ej.detail || ej.message || errText);
        } catch (_e) {
          throw new Error(errText || ("HTTP " + resp.status));
        }
      }
      var ct = (resp.headers.get("Content-Type") || "").toLowerCase();
      if (ct.indexOf("application/json") !== -1) {
        var j = await resp.json();
        if (j.ok === false || j.error) {
          throw new Error(j.error || "后端导出失败");
        }
        if (j.download_url) {
          var a = document.createElement("a");
          a.href = j.download_url;
          a.download = j.file_name || j.filename || fallbackFilename;
          document.body.appendChild(a);
          a.click();
          document.body.removeChild(a);
          showToast(j.message || successMsg || ("已导出：" + (j.file_name || fallbackFilename)), "success");
        } else {
          downloadBlob(JSON.stringify(j, null, 2), fallbackFilename, "application/json;charset=utf-8");
          showToast(successMsg || ("已导出：" + fallbackFilename), "success");
        }
      } else {
        var disp = resp.headers.get("Content-Disposition") || "";
        var match = disp.match(/filename\*=UTF-8''([^;]+)|filename="?([^";]+)"?/i);
        var fname = match ? decodeURIComponent(match[1] || match[2]) : fallbackFilename;
        var blob = await resp.blob();
        downloadBlob(blob, fname);
        showToast(successMsg || ("已导出：" + fname), "success");
      }
    } catch (err) {
      showToast("操作失败：" + err.message, "error");
    }
  }

  function exportProfileCsvLocal() {
    var prof = state.profile;
    if (!prof) return;
    var lines = ["桩号(m),类型,节点编号,井类,所属线路,地面高程(m),管中心高程(m),管底高程(m),动水压标高HGL(m),动水自由水头(m),静水压标高HGL(m),静水自由水头(m),管径De,SDR,减压状态,隐患提示"];
    prof.points.forEach(function (pt) {
      lines.push([
        pt.station_m.toFixed(3),
        pt.is_node ? (pt.prv_side === "in" ? "节点(减压前)" : "节点") : "管中折点",
        pt.node_number || "",
        pt.well_type || "",
        pt.line_name || "",
        pt.ground_elev.toFixed(3),
        pt.pipe_center_elev.toFixed(4),
        pt.pipe_invert_elev.toFixed(4),
        pt.hgl_dyn.toFixed(4),
        pt.fh_dyn.toFixed(4),
        pt.hgl_sta.toFixed(4),
        pt.fh_sta.toFixed(4),
        pt.de,
        pt.sdr_dyn,
        pt.prv_status_dyn || "",
        (pt.hazard_flags || []).join(";")
      ].join(","));
    });
    downloadBlob("\uFEFF" + lines.join("\r\n"), "纵断面_" + prof.root_node_number + "_" + prof.target_node_number + ".csv", "text/csv;charset=utf-8");
    showToast("已导出纵断面 CSV 表格", "success");
  }

  function exportProfileScrLocal() {
    var prof = state.profile;
    if (!prof) return;
    var zScale = 5.0;
    var lines = [
      "; AutoCAD 纵断面脚本 (预留接口) - " + prof.root_node_number + " -> " + prof.target_node_number,
      "; 水平 1:1 (桩号m), 竖向放大 " + zScale + "x",
      "-LAYER M PROF_GROUND C 34 PROF_GROUND ",
      "PLINE"
    ];
    prof.points.forEach(function (pt) { lines.push(pt.station_m.toFixed(3) + "," + (pt.ground_elev * zScale).toFixed(3)); });
    lines.push("");
    lines.push("-LAYER M PROF_PIPE C 4 PROF_PIPE ");
    lines.push("PLINE");
    prof.points.forEach(function (pt) { lines.push(pt.station_m.toFixed(3) + "," + (pt.pipe_center_elev * zScale).toFixed(3)); });
    lines.push("");
    lines.push("-LAYER M PROF_HGL_DYN C 1 PROF_HGL_DYN ");
    lines.push("PLINE");
    prof.points.forEach(function (pt) { lines.push(pt.station_m.toFixed(3) + "," + (pt.hgl_dyn * zScale).toFixed(3)); });
    lines.push("");
    lines.push("ZOOM E");
    downloadBlob(lines.join("\r\n") + "\r\n", "纵断面_" + prof.target_node_number + ".scr", "text/plain;charset=utf-8");
    showToast("已生成 AutoCAD .scr 纵断面预留脚本", "success");
  }

  async function handleExportMocPackage() {
    var scope = state.whScope;
    var selArr = Array.from(state.whManualPipes);
    if (scope === "selected_pipes" && selArr.length === 0) {
      showToast("请先勾选至少一条管段，或切换分析范围", "warn");
      return;
    }
    var fname = "水锤MOC输入包_" + scope + "_" + state.bundle.meta.baseline_hash + ".json";
    if (BACKEND_AVAILABLE) {
      await postBackendDownload("/api/export/water-hammer", {
        scenario: buildScenarioPayload(),
        condition: "dynamic",
        mode: state.mode,
        scope: scope,
        pipe_pis: selArr,
        selected_pipes: selArr,
        target_node_idx: state.profileTargetIdx,
        wh_params: state.whParams,
        valve_closure_s: state.whValveClosureS
      }, fname, "已导出标准 MOC 水锤输入包 JSON");
    } else {
      var pkg = Solver.exportMocInputPackage(
        state.bundle,
        state.hydDyn,
        scope,
        selArr,
        state.profileTargetIdx,
        state.whParams,
        { valve_closure_s: state.whValveClosureS }
      );
      downloadBlob(JSON.stringify(pkg, null, 2), fname, "application/json;charset=utf-8");
      showToast("已本地生成并下载水锤 MOC 输入包 JSON", "success");
    }
  }

  async function handleImportZones() {
    var fileInput = $("zone-import-file");
    var msgEl = $("zone-import-msg");
    if (!fileInput.files || !fileInput.files.length) {
      msgEl.textContent = "请先选择一个 .dxf 或 .json 片区多边形文件。";
      return;
    }
    var file = fileInput.files[0];
    var isJson = file.name.toLowerCase().endsWith(".json");
    var layerName = $("zone-import-layer").value.trim();

    if (isJson) {
      try {
        var txt = await file.text();
        var data = JSON.parse(txt);
        var imported = Array.isArray(data) ? data : (data.custom_zones || data.zones || []);
        if (!imported.length) throw new Error("JSON 文件中未找到有效多边形片区数组");
        imported.forEach(function (z, idx) {
          if (!z.polygon || z.polygon.length < 3) return;
          state.scenario.custom_zones.push({
            id: z.id || ("CZ-" + (state.scenario.custom_zones.length + 1)),
            name: z.name || ("导入片区 " + (idx + 1)),
            polygon: z.polygon
          });
        });
        state.activeZoneLayerTab = "custom_zones";
        syncZoneLayerButtons();
        recomputeAll(false);
        msgEl.textContent = "已成功导入 " + imported.length + " 个自定义片区！";
        showToast("已导入 " + imported.length + " 个自定义片区多边形", "success");
      } catch (err) {
        msgEl.textContent = "JSON 解析失败：" + err.message;
        showToast("JSON 导入失败：" + err.message, "error");
      }
      return;
    }

    // .dxf 文件导入需后端解析（JSON + Base64 上传，与 server.py /api/import/zones 对齐）
    if (!BACKEND_AVAILABLE) {
      msgEl.textContent = "DXF 原坐标解析请在本地工作台模式下使用；离线模式可直接导入 .json 多边形文件。";
      showToast("请在本地工作台模式下导入 DXF 文件", "warn");
      return;
    }
    try {
      var buf = await file.arrayBuffer();
      var bytes = new Uint8Array(buf);
      var binStr = "";
      var chunk = 0x8000;
      for (var c = 0; c < bytes.length; c += chunk) {
        binStr += String.fromCharCode.apply(null, bytes.subarray(c, c + chunk));
      }
      var b64 = btoa(binStr);
      var resp = await fetch("/api/import/zones", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          filename: file.name,
          content_base64: b64,
          layer_name: layerName || null,
          scenario: state.scenario
        })
      });
      var res = await resp.json();
      if (!resp.ok || res.ok === false || res.error) throw new Error(res.error || res.detail || ("HTTP " + resp.status));
      var zonesArr = res.custom_zones || res.zones || [];
      var existingIds = new Set(state.scenario.custom_zones.map(function (cz) { return cz.id; }));
      zonesArr.forEach(function (z) {
        var copy = Object.assign({}, z);
        if (!copy.id || existingIds.has(copy.id)) {
          var seq = state.scenario.custom_zones.length + 1;
          while (existingIds.has("CZ-" + seq)) seq++;
          copy.id = "CZ-" + seq;
        }
        existingIds.add(copy.id);
        state.scenario.custom_zones.push(copy);
      });
      state.activeZoneLayerTab = "custom_zones";
      syncZoneLayerButtons();
      recomputeAll(false);
      msgEl.textContent = "DXF 导入成功：共识别 " + zonesArr.length + " 个闭合片区。";
      showToast("已从 DXF 导入 " + zonesArr.length + " 个自定义片区", "success");
    } catch (err) {
      msgEl.textContent = "DXF 导入失败：" + err.message;
      showToast("DXF 导入失败：" + err.message, "error");
    }
  }

  function syncZoneLayerButtons() {
    document.querySelectorAll("#zone-layer-tabs .seg-btn").forEach(function (b) {
      b.classList.toggle("active", b.dataset.zlayer === state.activeZoneLayerTab);
    });
  }

  // =========================================================================
  // 12. 全部 UI 事件绑定
  // =========================================================================
  function bindUIEvents() {
    // 工况切换
    document.querySelectorAll("#cond-group .seg-btn").forEach(function (btn) {
      btn.addEventListener("click", function () {
        state.condition = btn.dataset.cond;
        document.querySelectorAll("#cond-group .seg-btn").forEach(function (b) {
          b.classList.toggle("active", b === btn);
        });
        recomputeAll(false);
      });
    });

    // 模式切换
    document.querySelectorAll("#mode-group .seg-btn").forEach(function (btn) {
      btn.addEventListener("click", function () {
        state.mode = btn.dataset.mode;
        document.querySelectorAll("#mode-group .seg-btn").forEach(function (b) {
          b.classList.toggle("active", b === btn);
        });
        recomputeAll(false);
      });
    });

    // 着色指标 & 自由水头分段/渐变视图切换
    function syncFhGradGroupVisibility() {
      var grp = $("fh-grad-group");
      if (grp) grp.classList.toggle("hidden", state.colorMetric !== "fh");
    }
    syncFhGradGroupVisibility();

    $("color-metric").addEventListener("change", function (ev) {
      state.colorMetric = ev.target.value;
      syncFhGradGroupVisibility();
      if (state.spotlightOn) {
        state.spotlightOn = false;
        updateSpotlightControls();
      }
      updateLegend();
      updateAll3DVisuals();
      renderProfileCanvas();
    });

    document.querySelectorAll("#fh-grad-group .seg-btn").forEach(function (btn) {
      btn.addEventListener("click", function () {
        state.fhGradientMode = (btn.dataset.fhgrad === "1");
        document.querySelectorAll("#fh-grad-group .seg-btn").forEach(function (b) {
          b.classList.toggle("active", (b.dataset.fhgrad === "1") === state.fhGradientMode);
        });
        if (state.spotlightOn) {
          state.spotlightOn = false;
          updateSpotlightControls();
        }
        updateLegend();
        updatePipes3D();
        updateNodes3D();
        renderProfileCanvas();
      });
    });

    // 视角切换 & 3D 操控工具（旋转 / 抓手平移） & 指南针 & 2D 旋转
    document.querySelectorAll("#view-group .seg-btn[data-view]").forEach(function (btn) {
      btn.addEventListener("click", function () { setViewMode(btn.dataset.view); });
    });
    $("btn-reset-cam").addEventListener("click", function () { resetCameraView(true); });

    document.querySelectorAll("#nav-tool-group .seg-btn[data-nav]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        state.navTool = btn.dataset.nav;
        if (state.viewMode === "2d") {
          showToast("当前为 2D 平面模式：左/中键平移，右键拖动或 Q/E 旋转", "");
        }
        applyCameraMouseBindings();
      });
    });

    if ($("btn-compass-north")) {
      $("btn-compass-north").addEventListener("click", resetCompassNorth);
    }
    if ($("rot2d-slider")) {
      $("rot2d-slider").addEventListener("input", function (ev) {
        apply2DRotation(parseFloat(ev.target.value));
      });
    }
    if ($("btn-rot2d-left")) {
      $("btn-rot2d-left").addEventListener("click", function () { apply2DRotation(state.yaw2dDeg - 15); });
    }
    if ($("btn-rot2d-right")) {
      $("btn-rot2d-right").addEventListener("click", function () { apply2DRotation(state.yaw2dDeg + 15); });
    }
    if ($("btn-rot2d-zero")) {
      $("btn-rot2d-zero").addEventListener("click", function () { apply2DRotation(0); });
    }

    // 纵断面全网最末端点下拉切换（显式设置幕墙与纵断面终点并聚焦该末端）
    if ($("leaf-selector")) {
      $("leaf-selector").addEventListener("change", function (ev) {
        var leafIdx = Number(ev.target.value);
        if (Number.isFinite(leafIdx)) {
          setProfileTarget(leafIdx, { select: true, focus: true });
        }
      });
    }

    // 3D 节点右键快捷菜单操作
    if ($("ncm-set-target")) {
      $("ncm-set-target").addEventListener("click", function () {
        var ni = gfx.contextMenuNodeIdx;
        closeNodeContextMenu();
        if (ni !== null) setProfileTarget(ni);
      });
    }
    if ($("ncm-focus-node")) {
      $("ncm-focus-node").addEventListener("click", function () {
        var ni = gfx.contextMenuNodeIdx;
        closeNodeContextMenu();
        if (ni !== null) selectNode(ni, true);
      });
    }

    // ---------------------------------------------------------------------
    // 交接契约 v2.0 安检门结果渲染（红/黄/绿灯卡片）
    // ---------------------------------------------------------------------
    function resetHandoffGatePanel() {
      var panel = $("handoff-gate-panel");
      if (!panel) return;
      panel.className = "handoff-gate-panel hidden";
      panel.innerHTML = "";
    }

    function handoffItemHtml(item, kind) {
      var code = escHtml(item && item.code ? item.code : "");
      var field = escHtml(item && item.field ? item.field : "");
      var msg = escHtml(item && item.message ? item.message : "");
      var hint = escHtml(item && item.fix_hint ? item.fix_hint : "");
      var cls = kind === "error" ? "handoff-item handoff-item-err" : "handoff-item handoff-item-warn";
      return '<div class="' + cls + '">' +
        '<div class="handoff-item-head"><span class="handoff-code">[' + code + ']</span>' +
        '<span class="handoff-field">' + field + '</span></div>' +
        '<div class="handoff-item-msg">' + msg + '</div>' +
        (hint ? ('<div class="handoff-item-hint">修复指引：' + hint + '</div>') : '') +
        '</div>';
    }

    function renderHandoffGateFailure(json) {
      var panel = $("handoff-gate-panel");
      if (!panel) return;
      var report = (json && json.handoff_report) || {};
      var errors = (report.errors || []).filter(function (it) { return it && (it.code || it.message); });
      var warnings = (report.warnings || []).filter(function (it) { return it && (it.code || it.message); });
      var summary = report.summary || {};
      var html = '<div class="handoff-card handoff-card-fail">' +
        '<div class="handoff-card-head">' +
        '<span class="handoff-dot handoff-dot-red"></span>' +
        '<span>交接契约 v' + escHtml(report.contract_version || "2.0") + ' 严格校验未通过 · 红灯拦截</span>' +
        '</div>' +
        '<div class="handoff-card-sub">' + escHtml((json && json.error) || "导入已被拦截以防数据失真。") + '</div>' +
        '<div class="handoff-card-meta">节点 ' + escHtml(String(summary.node_count !== undefined ? summary.node_count : "-")) +
        ' / 管段 ' + escHtml(String(summary.pipe_count !== undefined ? summary.pipe_count : "-")) +
        ' / 末端 ' + escHtml(String(summary.leaf_count !== undefined ? summary.leaf_count : "-")) +
        ' / 错误 ' + escHtml(String(errors.length)) + ' 项 / 提示 ' + escHtml(String(warnings.length)) + ' 项</div>' +
        '<div class="handoff-list">' + errors.map(function (e) { return handoffItemHtml(e, "error"); }).join("") + '</div>' +
        (warnings.length ? (
          '<div class="handoff-sub-title">提示项（不阻断导入，但建议一并修正）</div>' +
          '<div class="handoff-list">' + warnings.map(function (w) { return handoffItemHtml(w, "warning"); }).join("") + '</div>'
        ) : "") +
        '<div class="handoff-fix-footer">请按修复指引使用 water-pipe-hydraulics v3 修正后重导，或在确认风险后勾选上方“允许旧版 V1 模型兼容降级导入（不推荐）”。</div>' +
        '</div>';
      panel.className = "handoff-gate-panel";
      panel.innerHTML = html;
    }

    function renderHandoffGateSuccess(json) {
      var panel = $("handoff-gate-panel");
      if (!panel) return;
      var hc = (json && json.handoff_check) || {};
      if (!hc || hc.degraded === undefined) { resetHandoffGatePanel(); return; }
      var warnings = (hc.warnings || []).filter(function (it) { return it && (it.code || it.message); });
      if (hc.degraded === true) {
        var dhtml = '<div class="handoff-card handoff-card-warn">' +
          '<div class="handoff-card-head"><span class="handoff-dot handoff-dot-yellow"></span>' +
          '<span>已按旧版 V1 兼容降级模式导入（黄灯告警）</span></div>' +
          '<div class="handoff-card-sub">缺失户数 / 参数已按默认值补齐，结果仅供过渡参考；建议尽快按 v3 契约重新出模。</div>' +
          '<div class="handoff-card-meta">降级状态 ' + escHtml(hc.status || "FAIL") +
          ' / 错误 ' + escHtml(String(hc.error_count || 0)) + ' 项 / 提示 ' + escHtml(String(hc.warning_count || 0)) + ' 项</div>' +
          ((hc.errors || []).length ? ('<div class="handoff-list">' + hc.errors.map(function (e) { return handoffItemHtml(e, "error"); }).join("") + '</div>') : "") +
          (warnings.length ? ('<div class="handoff-list">' + warnings.map(function (w) { return handoffItemHtml(w, "warning"); }).join("") + '</div>') : "") +
          '</div>';
        panel.className = "handoff-gate-panel";
        panel.innerHTML = dhtml;
      } else if (warnings.length) {
        panel.className = "handoff-gate-panel";
        panel.innerHTML = '<div class="handoff-card handoff-card-warn">' +
          '<div class="handoff-card-head"><span class="handoff-dot handoff-dot-yellow"></span>' +
          '<span>交接契约 v' + escHtml(hc.contract_version || "2.0") + ' 严格校验通过，但存在 ' + escHtml(String(hc.warning_count || warnings.length)) + ' 项提示</span></div>' +
          '<div class="handoff-card-sub">导入已成功；以下提示不阻断使用，但建议按建议项一并核查修正。</div>' +
          '<div class="handoff-list">' + warnings.map(function (w) { return handoffItemHtml(w, "warning"); }).join("") + '</div>' +
          '</div>';
      } else {
        panel.className = "handoff-gate-panel";
        panel.innerHTML = '<div class="handoff-card handoff-card-ok">' +
          '<div class="handoff-card-head"><span class="handoff-dot handoff-dot-green"></span>' +
          '<span>交接契约 v' + escHtml(hc.contract_version || "2.0") + ' 严格校验通过，导入成功</span></div>' +
          '</div>';
      }
    }

    // 切换 / 导入项目弹窗（多项目本地后端 API）
    async function fetchAndReloadActiveBundle(respJson, fallbackMsg) {
      var newBundle = respJson && respJson.bundle ? respJson.bundle : null;
      if (!newBundle) {
        var bResp = await fetch("/api/bundle");
        if (!bResp.ok) throw new Error("重新加载项目数据包失败 (HTTP " + bResp.status + ")");
        newBundle = await bResp.json();
      }
      reloadProjectBundle(newBundle);
      $("modal-projects").classList.add("hidden");
      var pname = (newBundle.meta && (newBundle.meta.project_name || newBundle.meta.title)) || fallbackMsg || "新项目";
      var hc = (respJson && respJson.handoff_check) || (newBundle.meta && newBundle.meta.handoff_check) || {};
      if (hc && hc.degraded === true) {
        showToast("已按旧版降级模式导入：" + pname + "（错误 " + (hc.error_count || 0) + " 项 / 提示 " + (hc.warning_count || 0) + " 项，请尽快按 v3 契约重新出模）", "warn");
      } else if (hc && hc.degraded === false && (hc.warning_count || 0) > 0) {
        showToast("交接契约 v" + (hc.contract_version || "2.0") + " 严格校验通过，但存在 " + hc.warning_count + " 项提示，请核查：" + pname, "warn");
      } else if (hc && hc.degraded === false) {
        showToast("交接契约 v" + (hc.contract_version || "2.0") + " 严格校验通过，导入成功：" + pname, "success");
      } else {
        showToast("已切换至项目：" + pname, "success");
      }
    }

    async function switchToProject(projId, projName) {
      var msgEl = $("proj-modal-msg");
      if (msgEl) msgEl.textContent = "正在切换项目：" + (projName || projId) + "...";
      try {
        var resp = await fetch("/api/projects/switch", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ project_id: projId })
        });
        var j = await resp.json();
        if (!resp.ok || j.ok === false || j.error) {
          throw new Error(j.error || j.detail || ("HTTP " + resp.status));
        }
        await fetchAndReloadActiveBundle(j, projName || projId);
      } catch (err) {
        if (msgEl) msgEl.textContent = "切换失败：" + err.message;
        showToast("切换项目失败：" + err.message, "error");
      }
    }

    async function deleteCachedProject(projId, projName) {
      var msgEl = $("proj-modal-msg");
      if (msgEl) msgEl.textContent = "正在移除项目缓存：" + (projName || projId) + "...";
      try {
        var resp = await fetch("/api/projects/delete", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ project_id: projId })
        });
        var j = await resp.json();
        if (!resp.ok || j.ok === false || j.error) {
          throw new Error(j.error || j.detail || ("HTTP " + resp.status));
        }
        showToast("已移除缓存项目：" + (projName || projId), "success");
        // 若删掉了当前活跃项目，后端会自动切回内置项目，重新拉取 bundle
        if (state.bundle && state.bundle.active_project_id === projId) {
          await fetchAndReloadActiveBundle(null, "默认项目");
        }
        refreshProjectsList();
      } catch (err) {
        if (msgEl) msgEl.textContent = "移除失败：" + err.message;
        showToast("移除项目失败：" + err.message, "error");
      }
    }

    function getAllowLegacyFallback() {
      var cb = $("proj-allow-legacy");
      return !!(cb && cb.checked);
    }

    async function importProjectFromDir(dirPath, displayName) {
      var msgEl = $("proj-modal-msg");
      var cleanPath = String(dirPath || "").trim();
      if (!cleanPath) {
        if (msgEl) msgEl.textContent = "请先输入本地项目文件夹路径或 network_model.json 文件路径。";
        return;
      }
      resetHandoffGatePanel();
      var allowLegacy = getAllowLegacyFallback();
      if (msgEl) msgEl.textContent = "正在解析并构建 3D 工作台数据包（交接契约 v2.0 严格校验中），请稍候...";
      try {
        var resp = await fetch("/api/projects/import-dir", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            path: cleanPath,
            dir_path: cleanPath,
            project_dir: cleanPath,
            name: (displayName || "").trim() || null,
            project_name: (displayName || "").trim() || null,
            allow_legacy_fallback: Boolean(allowLegacy),
            strict: true
          })
        });
        var j = await resp.json();
        if (j && j.code === "HANDOFF_VALIDATION_FAILED" && j.handoff_report) {
          renderHandoffGateFailure(j);
          if (msgEl) msgEl.textContent = "导入已被交接契约门禁拦截：请按下方红灯卡片中的修复指引处理，或勾选旧版降级导入后重试。";
          showToast("交接契约 v2.0 严格校验未通过，已拦截导入（共 " + ((j.handoff_report.errors || []).length) + " 项错误）", "error");
          return;
        }
        if (!resp.ok || j.ok === false || j.error) {
          throw new Error(j.error || j.detail || ("HTTP " + resp.status));
        }
        renderHandoffGateSuccess(j);
        if (msgEl) msgEl.textContent = "";
        await fetchAndReloadActiveBundle(j, displayName || cleanPath);
      } catch (err) {
        if (msgEl) msgEl.textContent = "导入失败：" + err.message;
        showToast("导入项目失败：" + err.message, "error");
      }
    }

    async function refreshProjectsList() {
      var cachedEl = $("proj-cached-list");
      var discEl = $("proj-discovered-list");
      var msgEl = $("proj-modal-msg");
      if (!BACKEND_AVAILABLE || !cachedEl || !discEl) return;
      cachedEl.innerHTML = '<div class="muted-text">正在读取本地项目列表...</div>';
      discEl.innerHTML = '<div class="muted-text">正在扫描 output/ 目录...</div>';
      try {
        var resp = await fetch("/api/projects");
        var j = await resp.json();
        if (!resp.ok || j.ok === false || j.error) {
          throw new Error(j.error || j.detail || ("HTTP " + resp.status));
        }
        var activeId = j.active_project_id || j.current_project_id || j.active_id ||
          (state.bundle && state.bundle.meta && state.bundle.meta.project_id) || "";
        var activeHash = state.bundle && state.bundle.meta ? state.bundle.meta.baseline_hash : "";

        var rawProjects = j.cached_projects || j.projects || [];
        var rawDisc = j.discovered_projects || j.discovered || j.local_discovered || [];
        var cached = [];
        var discovered = rawDisc.slice();
        rawProjects.forEach(function (it) {
          if (it.status === "discovered" || it.cached === false || it.is_discovered) {
            discovered.push(it);
          } else {
            cached.push(it);
          }
        });

        if (!cached.length) {
          cachedEl.innerHTML = '<div class="muted-text">暂无已缓存项目，可从下方导入本地 V2 项目。</div>';
        } else {
          cachedEl.innerHTML = cached.map(function (p) {
            var pid = p.project_id || p.id || "";
            var pname = p.project_name || p.name || pid;
            var isCur = (activeId && pid === activeId) || (p.is_active === true) || (p.baseline_hash && p.baseline_hash === activeHash);
            var nStr = (p.node_count !== undefined ? (p.node_count + "节点 / ") : "") +
              (p.pipe_count !== undefined ? (p.pipe_count + "管") : "") +
              (p.total_hh !== undefined ? (" / " + p.total_hh + "户") : "");
            var actionHtml = isCur
              ? '<span class="mini-tag tag-ok">当前使用中</span>'
              : '<button class="btn btn-primary btn-sm" data-switch-pid="' + escHtml(pid) + '" data-switch-name="' + escHtml(pname) + '">一键切换</button>';
            if (!p.is_builtin) {
              actionHtml += ' <button class="btn btn-sm" data-del-pid="' + escHtml(pid) + '" data-del-name="' + escHtml(pname) + '" title="移除此导入缓存（不触碰原件）">移除</button>';
            }
            return '<div class="proj-item ' + (isCur ? "active-proj" : "") + '">' +
              '<div class="proj-item-info">' +
              '<div class="proj-item-name">' + escHtml(pname) + (p.is_builtin ? ' <span class="mini-tag">内置</span>' : '') + '</div>' +
              '<div class="proj-item-meta">' + escHtml(nStr || (p.baseline_hash ? ("Hash: " + p.baseline_hash) : pid)) + '</div>' +
              '</div>' +
              '<div class="row-actions">' + actionHtml + '</div>' +
              '</div>';
          }).join("");

          cachedEl.querySelectorAll("button[data-switch-pid]").forEach(function (b) {
            b.addEventListener("click", function () {
              switchToProject(b.dataset.switchPid, b.dataset.switchName);
            });
          });
          cachedEl.querySelectorAll("button[data-del-pid]").forEach(function (b) {
            b.addEventListener("click", function () {
              deleteCachedProject(b.dataset.delPid, b.dataset.delName);
            });
          });
        }

        if (!discovered.length) {
          discEl.innerHTML = '<div class="muted-text">未在 output/ 目录发现其它待导入的 V2 项目，可通过下方路径或文件直接导入。</div>';
        } else {
          discEl.innerHTML = discovered.map(function (d) {
            var dPath = d.dir_path || d.source_dir || d.path || d.model_path || "";
            var dName = d.project_name || d.name || dPath;
            var stats = (d.node_count !== undefined ? (d.node_count + "节点 / ") : "") +
              (d.pipe_count !== undefined ? (d.pipe_count + "管") : "") +
              (d.total_hh !== undefined ? (" / " + d.total_hh + "户") : "");
            var btnHtml = d.already_imported_id
              ? ('<button class="btn btn-primary btn-sm" data-disc-switch="' + escHtml(d.already_imported_id) + '" data-disc-name="' + escHtml(dName) + '">已导入·切换</button>')
              : ('<button class="btn btn-accent btn-sm" data-import-dir="' + escHtml(dPath) + '" data-import-name="' + escHtml(dName) + '">一键导入</button>');
            return '<div class="proj-item">' +
              '<div class="proj-item-info">' +
              '<div class="proj-item-name">' + escHtml(dName) + '</div>' +
              '<div class="proj-item-meta" title="' + escHtml(dPath) + '">' + escHtml((stats ? (stats + " · ") : "") + dPath) + '</div>' +
              '</div>' +
              btnHtml +
              '</div>';
          }).join("");

          discEl.querySelectorAll("button[data-import-dir]").forEach(function (b) {
            b.addEventListener("click", function () {
              importProjectFromDir(b.dataset.importDir, b.dataset.importName);
            });
          });
          discEl.querySelectorAll("button[data-disc-switch]").forEach(function (b) {
            b.addEventListener("click", function () {
              switchToProject(b.dataset.discSwitch, b.dataset.discName);
            });
          });
        }
        if (msgEl) msgEl.textContent = "";
      } catch (err) {
        cachedEl.innerHTML = '<div class="muted-text">读取失败：' + escHtml(err.message) + '</div>';
        discEl.innerHTML = "";
        if (msgEl) msgEl.textContent = "获取项目列表失败（请确认本地工作台服务已升级多项目接口）：" + err.message;
      }
    }

    if ($("btn-project-switch")) {
      $("btn-project-switch").addEventListener("click", function () {
        if (!BACKEND_AVAILABLE) {
          showToast("请在本地工作台模式下切换项目", "warn");
          return;
        }
        $("modal-projects").classList.remove("hidden");
        $("proj-modal-msg").textContent = "";
        resetHandoffGatePanel();
        refreshProjectsList();
      });
    }
    if ($("btn-close-projects")) {
      $("btn-close-projects").addEventListener("click", function () {
        $("modal-projects").classList.add("hidden");
        resetHandoffGatePanel();
      });
    }
    if ($("btn-proj-refresh")) {
      $("btn-proj-refresh").addEventListener("click", refreshProjectsList);
    }
    if ($("btn-proj-import-dir")) {
      $("btn-proj-import-dir").addEventListener("click", function () {
        importProjectFromDir($("proj-dir-path").value, $("proj-dir-name").value);
      });
    }
    if ($("btn-proj-import-files")) {
      $("btn-proj-import-files").addEventListener("click", async function () {
        var msgEl = $("proj-modal-msg");
        var modelInp = $("proj-file-model");
        if (!modelInp || !modelInp.files || !modelInp.files.length) {
          if (msgEl) msgEl.textContent = "请至少选择必选文件 network_model.json。";
          return;
        }
        var nmFile = modelInp.files[0];
        var gcdInp = $("proj-file-gcd");
        var pipesInp = $("proj-file-pipes");
        var gcdFile = (gcdInp && gcdInp.files && gcdInp.files.length) ? gcdInp.files[0] : null;
        var pipesFile = (pipesInp && pipesInp.files && pipesInp.files.length) ? pipesInp.files[0] : null;
        var projName = ($("proj-files-name") ? $("proj-files-name").value.trim() : "") || nmFile.name.replace(/\.json$/i, "");
        var allowLegacy = getAllowLegacyFallback();

        resetHandoffGatePanel();
        if (msgEl) msgEl.textContent = "正在编码并上传文件，请稍候...";
        try {
          var nmB64 = await fileToBase64(nmFile);
          var gcdB64 = gcdFile ? await fileToBase64(gcdFile) : null;
          var pipesB64 = pipesFile ? await fileToBase64(pipesFile) : null;
          var resp = await fetch("/api/projects/import-files", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              project_name: projName,
              model_json_base64: nmB64,
              gcd_tsv_base64: gcdB64,
              pipes_jsonl_base64: pipesB64,
              allow_legacy_fallback: Boolean(allowLegacy),
              strict: true
            })
          });
          var j = await resp.json();
          if (j && j.code === "HANDOFF_VALIDATION_FAILED" && j.handoff_report) {
            renderHandoffGateFailure(j);
            if (msgEl) msgEl.textContent = "上传已被交接契约门禁拦截：请按下方红灯卡片中的修复指引处理，或勾选旧版降级导入后重试。";
            showToast("交接契约 v2.0 严格校验未通过，已拦截上传导入（共 " + ((j.handoff_report.errors || []).length) + " 项错误）", "error");
            return;
          }
          if (!resp.ok || j.ok === false || j.error) {
            throw new Error(j.error || j.detail || ("HTTP " + resp.status));
          }
          renderHandoffGateSuccess(j);
          if (msgEl) msgEl.textContent = "";
          await fetchAndReloadActiveBundle(j, projName);
          modelInp.value = "";
          if (gcdInp) gcdInp.value = "";
          if (pipesInp) pipesInp.value = "";
        } catch (err) {
          if (msgEl) msgEl.textContent = "上传导入失败：" + err.message;
          showToast("上传导入失败：" + err.message, "error");
        }
      });
    }

    // 重置全部改动
    $("btn-reset-all").addEventListener("click", function () {
      state.scenario.global_params = {};
      state.scenario.pipe_overrides = {};
      state.scenario.node_prvs = {};
      state.scenario.node_hh_overrides = {};
      state.highlightedZoneIds.clear();
      populateGlobalParamInputs();
      recomputeAll(false);
      showToast("已重置全部参数至 V2 基准态（点击「保存修改」可同步写回源文件）", "success");
    });

    // 保存修改至工程源文件
    if ($("btn-save-project")) {
      $("btn-save-project").addEventListener("click", function () {
        saveProjectStateToSource();
      });
    }

    // 顶部导出按钮
    $("btn-export-excel").addEventListener("click", function () {
      postBackendDownload("/api/export/excel", {
        scenario: buildScenarioPayload(),
        condition: state.condition,
        mode: state.mode,
        baseline_hash: state.bundle.meta.baseline_hash
      }, "山区示范村_供水管网水力计算书_工作台回灌.xlsx", "已回灌 V2 模板并生成正式 Excel 计算书");
    });

    $("btn-export-offline").addEventListener("click", function () {
      postBackendDownload("/api/export/offline-html", {
        scenario: buildScenarioPayload(),
        condition: state.condition,
        mode: state.mode,
        baseline_hash: state.bundle.meta.baseline_hash
      }, "山区示范村_3D水力工作台_离线预览版.html", "已打包单文件离线预览 HTML");
    });

    // 方案存取弹窗
    async function refreshServerScenarios() {
      var wrap = $("server-scenarios-wrap");
      var listEl = $("server-scenarios-list");
      if (!BACKEND_AVAILABLE || !wrap || !listEl) return;
      try {
        var resp = await fetch("/api/scenarios");
        var j = await resp.json();
        if (!resp.ok || !j.ok) return;
        var items = j.scenarios || [];
        if (!items.length) {
          wrap.classList.add("hidden");
          return;
        }
        wrap.classList.remove("hidden");
        listEl.innerHTML = items.map(function (it) {
          return '<div class="edit-item">' +
            '<span><strong>' + escHtml(it.name) + '</strong> <span class="muted-text">' + escHtml(it.saved_at) + '</span></span>' +
            '<button class="btn btn-sm" data-load-scen="' + escHtml(it.name) + '">加载</button>' +
            '</div>';
        }).join("");
        listEl.querySelectorAll("button[data-load-scen]").forEach(function (btn) {
          btn.addEventListener("click", async function () {
            try {
              var r2 = await fetch("/api/scenarios/" + encodeURIComponent(btn.dataset.loadScen));
              var j2 = await r2.json();
              if (!r2.ok || !j2.ok) throw new Error(j2.error || ("HTTP " + r2.status));
              var sc = j2.scenario || {};
              state.scenario = {
                global_params: sc.global_params || {},
                pipe_overrides: sc.pipe_overrides || {},
                node_prvs: sc.node_prvs || {},
                node_hh_overrides: sc.node_hh_overrides || {},
                zone_names: sc.zone_names || {},
                custom_zones: sc.custom_zones || []
              };
              if (sc.condition === "dynamic" || sc.condition === "static") state.condition = sc.condition;
              if (sc.mode === "check" || sc.mode === "design") state.mode = sc.mode;
              syncConditionModeButtons();
              populateGlobalParamInputs();
              recomputeAll(true);
              $("modal-scenario").classList.add("hidden");
              showToast("已从工作台加载方案：" + btn.dataset.loadScen, "success");
            } catch (e) {
              showToast("加载方案失败：" + e.message, "error");
            }
          });
        });
      } catch (_e) { /* ignore */ }
    }

    $("btn-scenario-io").addEventListener("click", function () {
      $("modal-scenario").classList.remove("hidden");
      $("scenario-modal-msg").textContent = "";
      refreshServerScenarios();
    });
    $("btn-close-modal").addEventListener("click", function () {
      $("modal-scenario").classList.add("hidden");
    });
    $("btn-scen-download-json").addEventListener("click", function () {
      var name = $("scenario-name-input").value.trim() || "山区示范村方案";
      var payload = {
        schema: "wn3d-scenario-v1",
        name: name,
        baseline_hash: state.bundle.meta.baseline_hash,
        condition: state.condition,
        mode: state.mode,
        scenario: state.scenario,
        saved_at: new Date().toISOString()
      };
      downloadBlob(JSON.stringify(payload, null, 2), name + ".json", "application/json;charset=utf-8");
      $("scenario-modal-msg").textContent = "已下载方案文件：" + name + ".json";
    });
    $("btn-scen-save-server").addEventListener("click", async function () {
      if (!BACKEND_AVAILABLE) return;
      var name = $("scenario-name-input").value.trim() || "山区示范村方案";
      try {
        var resp = await fetch("/api/scenario/save", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            name: name,
            baseline_hash: state.bundle.meta.baseline_hash,
            condition: state.condition,
            mode: state.mode,
            scenario: buildScenarioPayload()
          })
        });
        var j = await resp.json();
        if (!resp.ok || j.error) throw new Error(j.error || ("HTTP " + resp.status));
        $("scenario-modal-msg").textContent = "服务端保存成功：" + (j.file_path || j.path || name);
        showToast("方案已保存至工作台目录", "success");
        refreshServerScenarios();
      } catch (err) {
        $("scenario-modal-msg").textContent = "保存失败：" + err.message;
        showToast("方案保存失败：" + err.message, "error");
      }
    });
    $("scenario-load-file").addEventListener("change", async function (ev) {
      if (!ev.target.files || !ev.target.files.length) return;
      try {
        var txt = await ev.target.files[0].text();
        var data = JSON.parse(txt);
        if (data.baseline_hash && data.baseline_hash !== state.bundle.meta.baseline_hash) {
          showToast("注意：该方案基线哈希(" + data.baseline_hash + ")与当前基线不完全一致，已尝试兼容加载", "warn");
        }
        var sc = data.scenario || data;
        state.scenario = {
          global_params: sc.global_params || {},
          pipe_overrides: sc.pipe_overrides || {},
          node_prvs: sc.node_prvs || {},
          node_hh_overrides: sc.node_hh_overrides || {},
          zone_names: sc.zone_names || {},
          custom_zones: sc.custom_zones || []
        };
        if (data.condition === "dynamic" || data.condition === "static") state.condition = data.condition;
        if (data.mode === "check" || data.mode === "design") state.mode = data.mode;
        syncConditionModeButtons();
        populateGlobalParamInputs();
        recomputeAll(true);
        $("modal-scenario").classList.add("hidden");
        showToast("已成功加载方案：" + (data.name || ev.target.files[0].name), "success");
      } catch (err) {
        $("scenario-modal-msg").textContent = "读取方案失败：" + err.message;
        showToast("读取方案失败：" + err.message, "error");
      }
      ev.target.value = "";
    });

    // 左上悬浮控制条：全管路水压着色 vs 改动影响聚光灯 + 管线粗细 + 高程夸张 + 图层
    $("btn-toggle-overlay").addEventListener("click", function () {
      var body = $("overlay-body");
      body.classList.toggle("collapsed");
      $("btn-toggle-overlay").textContent = body.classList.contains("collapsed") ? "▸" : "▾";
    });
    document.querySelectorAll("#color-mode-seg .seg-btn").forEach(function (btn) {
      btn.addEventListener("click", function () {
        var cm = btn.dataset.cmode;
        if (cm === "spotlight") {
          if (!state.attribution || state.attribution.group_count === 0) {
            showToast("当前无参数改动，调整管径/减压阀/户数后即可开启改动影响聚光灯", "warn");
            return;
          }
          state.spotlightOn = true;
        } else {
          state.spotlightOn = false;
          if (state.sensitivityRes) {
            state.sensitivityRes = null;
            $("sensitivity-banner").classList.add("hidden");
          }
        }
        updateSpotlightControls();
        updateLegend();
        updateAll3DVisuals();
      });
    });
    if ($("pipe-scale-slider")) {
      $("pipe-scale-slider").addEventListener("input", function (ev) {
        state.pipeScale = parseFloat(ev.target.value);
        $("pipe-scale-val").textContent = state.pipeScale.toFixed(1) + "x";
        updatePipes3D();
        updateNodes3D();
      });
    }
    if ($("node-scale-slider")) {
      $("node-scale-slider").addEventListener("input", function (ev) {
        state.nodeScale = parseFloat(ev.target.value);
        $("node-scale-val").textContent = state.nodeScale.toFixed(1) + "x";
        updateNodes3D();
      });
    }
    $("z-exag-slider").addEventListener("input", function (ev) {
      state.zExag = parseFloat(ev.target.value);
      $("z-exag-val").textContent = state.zExag.toFixed(1) + "x";
      updateAll3DVisuals();
    });

    var layerBindings = [
      ["lyr-grid", "grid"],
      ["lyr-tin", "tin"],
      ["lyr-wire", "wire"],
      ["lyr-tin-alpha", "tinAlpha"],
      ["lyr-nodes", "nodes"],
      ["lyr-hazards", "hazards"],
      ["lyr-curtain", "curtain"],
      ["lyr-labels", "labels"],
      ["lyr-custom-zones", "customZones"]
    ];
    layerBindings.forEach(function (pair) {
      var el = $(pair[0]);
      if (el) {
        el.addEventListener("change", function (ev) {
          state.layers[pair[1]] = ev.target.checked;
          updateAll3DVisuals();
        });
      }
    });

    // 幕墙水头参考线勾选与高度输入（3D 立体幕墙与 2D 纵断面实时同步）
    if ($("lyr-curtain-ref-head")) {
      $("lyr-curtain-ref-head").addEventListener("change", function (ev) {
        state.layers.curtainRefHead = ev.target.checked;
        updateHglCurtain3D();
        renderProfileCanvas();
      });
    }
    if ($("curtain-ref-head-input")) {
      var refHeadInput = $("curtain-ref-head-input");
      refHeadInput.addEventListener("input", function () {
        var raw = parseFloat(refHeadInput.value);
        if (!Number.isFinite(raw) || raw < 0) {
          state.curtainRefHeadM = 0;
        } else {
          state.curtainRefHeadM = Math.min(500, raw);
        }
        updateHglCurtain3D();
        renderProfileCanvas();
      });
      refHeadInput.addEventListener("change", function () {
        var raw = parseFloat(refHeadInput.value);
        var cleanVal = !Number.isFinite(raw) ? 40 : Math.max(0, Math.min(500, raw));
        state.curtainRefHeadM = cleanVal;
        refHeadInput.value = formatRefHeadNum(cleanVal);
        updateHglCurtain3D();
        renderProfileCanvas();
      });
    }

    // 左下常驻图例：自由水头自定义配色交互（图例色块直选 + 展开编辑区 + 预设切换）
    renderFhPaletteEditor();
    if ($("btn-legend-palette")) {
      $("btn-legend-palette").addEventListener("click", function () {
        var ed = $("legend-palette-editor");
        if (!ed) return;
        var willShow = ed.classList.contains("hidden");
        ed.classList.toggle("hidden", !willShow);
        $("btn-legend-palette").classList.toggle("active", willShow);
        if (willShow) renderFhPaletteEditor();
      });
    }
    if ($("legend-items")) {
      $("legend-items").addEventListener("input", function (ev) {
        var inp = ev.target.closest("input.legend-swatch-picker[data-fh-idx]");
        if (!inp) return;
        applyFhColorChange(Number(inp.dataset.fhIdx), inp.value, true);
      });
    }
    if ($("legend-palette-grid")) {
      $("legend-palette-grid").addEventListener("input", function (ev) {
        var inp = ev.target.closest("input.legend-swatch-picker[data-fh-idx]");
        if (!inp) return;
        applyFhColorChange(Number(inp.dataset.fhIdx), inp.value, false);
      });
    }
    if ($("btn-fh-reset-default")) {
      $("btn-fh-reset-default").addEventListener("click", function () {
        applyFhPresetColors(
          DEFAULT_FH_STOPS.map(function (st) { return st.color; }),
          "已恢复默认水压配色（亮绿/深绿/亮黄/鲜红）"
        );
      });
    }
    if ($("btn-fh-preset-warm")) {
      $("btn-fh-preset-warm").addEventListener("click", function () {
        applyFhPresetColors(
          WARM_RED_FH_COLORS,
          "已切换为暖红阶配色预设（琥珀黄→橙红→鲜红→深紫红）"
        );
      });
    }

    // 隐患抽屉
    $("btn-hazard-list").addEventListener("click", function () {
      $("hazard-popover").classList.toggle("hidden");
    });

    // 灵敏度模式
    function launchSensitivity() {
      var ni = state.selectedNodeIdx !== null ? state.selectedNodeIdx : state.profileTargetIdx;
      state.sensitivityRes = Solver.computeNodeSensitivity(state.bundle, state.hydCurr, ni);
      $("sensitivity-banner-text").textContent = "解析灵敏度热力图：点击节点 " + state.bundle.nodes[ni].node_number + " 增加户数对全网水头梯度";
      $("sensitivity-banner").classList.remove("hidden");
      updateLegend();
      updateAll3DVisuals();
      renderSensitivityTable();
    }
    $("btn-run-sensitivity").addEventListener("click", launchSensitivity);
    $("btn-node-sensitivity").addEventListener("click", function () {
      switchRightTab("attribution");
      launchSensitivity();
    });
    $("btn-exit-sensitivity").addEventListener("click", function () {
      state.sensitivityRes = null;
      $("sensitivity-banner").classList.add("hidden");
      updateLegend();
      updateAll3DVisuals();
      renderSensitivityTable();
    });

    // 纵断面头部按钮
    $("btn-bottlenecks").addEventListener("click", function () {
      $("bottleneck-popover").classList.toggle("hidden");
    });
    $("btn-close-bottlenecks").addEventListener("click", function () {
      $("bottleneck-popover").classList.add("hidden");
    });
    $("btn-prof-json").addEventListener("click", function () {
      if (!state.profile) return;
      downloadBlob(JSON.stringify(state.profile, null, 2), "纵断面_" + state.profile.target_node_number + ".json", "application/json;charset=utf-8");
      showToast("已导出纵断面 JSON 数据", "success");
    });
    $("btn-prof-csv").addEventListener("click", exportProfileCsvLocal);

    // 标准纵断面 CAD/DWG 出图设置弹窗
    (function initZdmExportModal() {
      var modal = $("modal-zdm-export");
      var btnOpen = $("btn-prof-dwg-modal");
      var btnClose = $("btn-close-zdm-modal");
      var btnCancel = $("btn-zdm-cancel");
      var btnStart = $("btn-zdm-start-export");
      var hPreset = $("zdm-h-scale-preset");
      var hInput = $("zdm-h-scale-input");
      var vPreset = $("zdm-v-scale-preset");
      var vInput = $("zdm-v-scale-input");
      var statusBox = $("zdm-export-status");
      var resultBox = $("zdm-export-result");
      var pathLabel = $("zdm-current-path-label");
      var isExporting = false;

      if (!modal || !btnOpen) return;

      function syncSelectFromInput(selectEl, inputEl) {
        if (!selectEl || !inputEl) return;
        var val = Number(inputEl.value);
        var matched = false;
        if (isFinite(val) && val > 0) {
          for (var i = 0; i < selectEl.options.length; i++) {
            var optVal = selectEl.options[i].value;
            if (optVal !== "custom" && Math.abs(Number(optVal) - val) < 1e-6) {
              selectEl.value = optVal;
              matched = true;
              break;
            }
          }
        }
        if (!matched) selectEl.value = "custom";
      }

      function bindScalePair(selectEl, inputEl) {
        if (!selectEl || !inputEl) return;
        selectEl.addEventListener("change", function () {
          if (selectEl.value === "custom") {
            inputEl.focus();
            inputEl.select();
          } else {
            inputEl.value = selectEl.value;
          }
        });
        inputEl.addEventListener("input", function () {
          syncSelectFromInput(selectEl, inputEl);
        });
      }

      bindScalePair(hPreset, hInput);
      bindScalePair(vPreset, vInput);

      // =====================================================================
      // 纵断面配置内核：16 栏定义 / 5 条曲线 / 内置预设 / localStorage 记忆
      // =====================================================================
      var LS_CUSTOM_PRESETS = "wb_cad_profile_custom_presets_v1";
      var LS_LAST_CFG = "wb_cad_profile_last_cfg_v1";

      var CURVE_DEFS = [
        { key: "ground_line", label: "地面线（含地面短斜线 dmfh）", def: true },
        { key: "pipe_line", label: "给水管道双线（管顶 + 管底）", def: true },
        { key: "dyn_hgl", label: "动水压线", def: true },
        { key: "static_hgl", label: "静水压线", def: false },
        { key: "ref_head_line", label: "水头参考线（管中心 + 参考水头）", def: false }
      ];

      // 顺序即默认自上而下顺序；height/text 为 null 表示自动适配
      var ROW_DEFS = [
        { key: "nat_ground_elev", label: "自然地面标高", h: 15, t: 2.5, on: true },
        { key: "des_ground_elev", label: "设计地面标高", h: 15, t: 2.5, on: true },
        { key: "pipe_invert_elev", label: "设计管内底标高", h: 15, t: 2.5, on: true },
        { key: "pipe_cover", label: "管顶覆土", h: 10, t: 2.5, on: true },
        { key: "dia_slope", label: "管径及坡度", h: 10, t: null, on: true },
        { key: "horiz_dist", label: "平面距离", h: 10, t: null, on: true },
        { key: "well_no", label: "井编号", h: 10, t: null, on: true },
        { key: "pipe_station", label: "管道桩号", h: 15, t: 2.5, on: true },
        { key: "pipe_center_elev", label: "设计管中心标高", h: 15, t: 2.5, on: false },
        { key: "pipe_invert_depth", label: "管内底埋深", h: 10, t: 2.5, on: false },
        { key: "pipe_dia", label: "管径", h: 10, t: null, on: false },
        { key: "pipe_material", label: "管材", h: 10, t: null, on: false },
        { key: "slope_dist", label: "坡度及平面距离", h: 10, t: null, on: false },
        { key: "well_no_spec", label: "井编号及规格", h: 12, t: null, on: false },
        { key: "plan_sketch", label: "平面简图", h: 14, t: null, on: false },
        { key: "dyn_free_head", label: "动水自由水头", h: 12, t: 2.5, on: false }
      ];

      var ROW_DEF_MAP = {};
      for (var rdI = 0; rdI < ROW_DEFS.length; rdI++) ROW_DEF_MAP[ROW_DEFS[rdI].key] = ROW_DEFS[rdI];

      var BUILTIN_PRESETS = [
        {
          name: "标准版",
          curves: { ground_line: true, pipe_line: true, dyn_hgl: true, static_hgl: false, ref_head_line: false },
          rows: ["nat_ground_elev", "des_ground_elev", "pipe_invert_elev", "pipe_cover",
            "dia_slope", "horiz_dist", "well_no", "pipe_station"]
        },
        {
          name: "精简版",
          curves: { ground_line: true, pipe_line: true, dyn_hgl: true, static_hgl: false, ref_head_line: false },
          rows: ["nat_ground_elev", "pipe_invert_elev", "pipe_cover",
            "dia_slope", "horiz_dist", "well_no", "pipe_station"]
        },
        {
          name: "管材与水力核查版",
          curves: { ground_line: true, pipe_line: true, dyn_hgl: true, static_hgl: false, ref_head_line: false },
          rows: ["nat_ground_elev", "pipe_invert_elev", "pipe_cover", "pipe_dia", "pipe_material",
            "slope_dist", "dyn_free_head", "well_no", "pipe_station"]
        },
        {
          name: "1215预设",
          curves: { ground_line: true, pipe_line: true, dyn_hgl: true, static_hgl: false, ref_head_line: false },
          rows: ["nat_ground_elev", "des_ground_elev", "pipe_center_elev", "pipe_cover",
            "pipe_material", "dia_slope", "horiz_dist", "well_no", "pipe_station"]
        }
      ];

      // 图幅可用高度基准（与后端 header_y0 + grid_base_y_rel + lower_max_h 一致）
      function paperUsableHeight(paper) {
        return String(paper || "A2").toUpperCase() === "A3" ? 179 : 240;
      }

      function buildDefaultCurves() {
        var c = {};
        for (var i = 0; i < CURVE_DEFS.length; i++) c[CURVE_DEFS[i].key] = !!CURVE_DEFS[i].def;
        return c;
      }

      function buildDefaultRows() {
        return ROW_DEFS.map(function (d) {
          return { key: d.key, label: d.label, enabled: !!d.on, height_mm: null, text_height_mm: null };
        });
      }

      function buildDefaultCfg() {
        return { curves: buildDefaultCurves(), rows: buildDefaultRows(), refHeadM: 40, presetName: "标准版" };
      }

      function cfgFromPreset(preset) {
        var cfg = buildDefaultCfg();
        var c = preset.curves || {};
        for (var k in c) if (Object.prototype.hasOwnProperty.call(c, k)) cfg.curves[k] = !!c[k];
        var ordered = [];
        (preset.rows || []).forEach(function (key) {
          if (ROW_DEF_MAP[key]) ordered.push({
            key: key, label: ROW_DEF_MAP[key].label, enabled: true, height_mm: null, text_height_mm: null
          });
        });
        // 未列出的 16 栏补在末尾并关闭，保证结构与后端一致
        ROW_DEFS.forEach(function (d) {
          var found = ordered.some(function (r) { return r.key === d.key; });
          if (!found) ordered.push({ key: d.key, label: d.label, enabled: false, height_mm: null, text_height_mm: null });
        });
        cfg.rows = ordered;
        cfg.presetName = preset.name;
        if (preset.refHeadM !== undefined && preset.refHeadM !== null) cfg.refHeadM = Number(preset.refHeadM);
        return cfg;
      }

      function safeReadJson(key, fallback) {
        try {
          var raw = window.localStorage ? window.localStorage.getItem(key) : null;
          if (!raw) return fallback;
          var obj = JSON.parse(raw);
          return (obj === null || obj === undefined) ? fallback : obj;
        } catch (e) {
          return fallback;
        }
      }

      function safeWriteJson(key, value) {
        try {
          if (window.localStorage) window.localStorage.setItem(key, JSON.stringify(value));
          return true;
        } catch (e) {
          return false;
        }
      }

      // 兼容外部（含旧版）配置：缺字段自动补齐
      function sanitizeCfg(raw) {
        if (!raw || typeof raw !== "object") return buildDefaultCfg();
        var cfg = buildDefaultCfg();
        var i;
        if (raw.curves && typeof raw.curves === "object") {
          for (i = 0; i < CURVE_DEFS.length; i++) {
            var ck = CURVE_DEFS[i].key;
            if (raw.curves[ck] !== undefined) cfg.curves[ck] = !!raw.curves[ck];
          }
        }
        if (Array.isArray(raw.rows) && raw.rows.length) {
          var seen = {};
          var out = [];
          raw.rows.forEach(function (r) {
            if (!r) return;
            var key = (typeof r === "string") ? r : r.key;
            if (!key || !ROW_DEF_MAP[key] || seen[key]) return;
            seen[key] = true;
            var hh = (typeof r === "object" && r.height_mm !== null && r.height_mm !== undefined && r.height_mm !== "")
              ? Number(r.height_mm) : null;
            var tt = (typeof r === "object" && r.text_height_mm !== null && r.text_height_mm !== undefined && r.text_height_mm !== "")
              ? Number(r.text_height_mm) : null;
            out.push({
              key: key,
              label: ROW_DEF_MAP[key].label,
              enabled: (typeof r === "object") ? (r.enabled === undefined ? true : !!r.enabled) : true,
              height_mm: (hh !== null && isFinite(hh) && hh > 0) ? hh : null,
              text_height_mm: (tt !== null && isFinite(tt) && tt > 0) ? tt : null
            });
          });
          ROW_DEFS.forEach(function (d) {
            if (!seen[d.key]) out.push({ key: d.key, label: d.label, enabled: false, height_mm: null, text_height_mm: null });
          });
          cfg.rows = out;
        }
        var rf = Number(raw.refHeadM);
        if (!isFinite(rf) || rf < 0) rf = Number(raw.ref_head_m);
        cfg.refHeadM = (isFinite(rf) && rf >= 0) ? Math.min(500, rf) : 40;
        cfg.presetName = raw.presetName || (raw.preset_name || "");
        return cfg;
      }

      function readCustomPresets() {
        var arr = safeReadJson(LS_CUSTOM_PRESETS, []);
        if (!Array.isArray(arr)) return [];
        return arr.filter(function (p) { return p && p.name && (p.curves || p.rows); }).map(function (p) {
          return {
            name: String(p.name).slice(0, 24),
            curves: p.curves || {},
            rows: p.rows || [],
            refHeadM: Number(p.refHeadM || 40),
            builtin: false
          };
        });
      }

      function writeCustomPresets(arr) {
        return safeWriteJson(LS_CUSTOM_PRESETS, arr);
      }

      function isPresetNameTaken(name) {
        var n = String(name || "").trim();
        if (!n) return true;
        for (var i = 0; i < BUILTIN_PRESETS.length; i++) if (BUILTIN_PRESETS[i].name === n) return true;
        var custom = readCustomPresets();
        for (var j = 0; j < custom.length; j++) if (custom[j].name === n) return true;
        return false;
      }

      // 当前活动配置
      var curCfg = buildDefaultCfg();
      var advOpen = false;
      var suppressPersist = false;

      var curveListEl = $("zdm-curve-list");
      var refHeadRowEl = $("zdm-ref-head-row");
      var refHeadInput = $("zdm-ref-head-input");
      var rowListEl = $("zdm-row-list");
      var rowSummaryEl = $("zdm-row-summary");
      var advBodyEl = $("zdm-adv-body");
      var advListEl = $("zdm-adv-list");
      var advToggle = $("btn-zdm-adv-toggle");
      var presetChipsEl = $("zdm-preset-chips");
      var presetNameInput = $("zdm-preset-name");

      function currentRefHeadDefault() {
        var v = Number(state.curtainRefHeadM);
        return (isFinite(v) && v > 0) ? v : 40;
      }

      function persistCfg() {
        if (suppressPersist) return;
        safeWriteJson(LS_LAST_CFG, {
          curves: curCfg.curves,
          rows: curCfg.rows,
          ref_head_m: curCfg.refHeadM,
          preset_name: curCfg.presetName
        });
      }

      function applyCfg(cfg, presetName, persist) {
        curCfg = sanitizeCfg(cfg);
        if (presetName !== undefined && presetName !== null) curCfg.presetName = presetName;
        if (refHeadInput) refHeadInput.value = String(curCfg.refHeadM);
        renderAll(true);
        if (persist !== false) persistCfg();
      }

      function renderCurves() {
        if (!curveListEl) return;
        curveListEl.innerHTML = CURVE_DEFS.map(function (d) {
          var checked = curCfg.curves[d.key] ? " checked" : "";
          return '<label class="zdm-check-item" for="zdm-curve-' + d.key + '">' +
            '<input type="checkbox" id="zdm-curve-' + d.key + '" data-curve="' + d.key + '"' + checked + ' />' +
            '<span>' + escHtml(d.label) + '</span></label>';
        }).join("");
        curveListEl.querySelectorAll("input[data-curve]").forEach(function (el) {
          el.addEventListener("change", function () {
            curCfg.curves[el.dataset.curve] = !!el.checked;
            curCfg.presetName = "";
            refreshRefHeadVisibility();
            renderPresetChips();
            persistCfg();
          });
        });
        refreshRefHeadVisibility();
      }

      function refreshRefHeadVisibility() {
        if (!refHeadRowEl) return;
        refHeadRowEl.classList.toggle("hidden", !curCfg.curves.ref_head_line);
      }

      function renderRows() {
        if (!rowListEl) return;
        rowListEl.innerHTML = curCfg.rows.map(function (r) {
          var checked = r.enabled ? " checked" : "";
          var defTxt = ROW_DEF_MAP[r.key] ? (ROW_DEF_MAP[r.key].h + "mm") : "";
          return '<label class="zdm-row-check" for="zdm-row-' + r.key + '">' +
            '<input type="checkbox" id="zdm-row-' + r.key + '" data-row="' + r.key + '"' + checked + ' />' +
            '<span class="zdm-row-label" title="' + escHtml(r.label) + '">' + escHtml(r.label) + '</span>' +
            '<span class="zdm-row-default">' + escHtml(defTxt) + '</span></label>';
        }).join("");
        rowListEl.querySelectorAll("input[data-row]").forEach(function (el) {
          el.addEventListener("change", function () {
            var key = el.dataset.row;
            curCfg.rows.forEach(function (r) { if (r.key === key) r.enabled = !!el.checked; });
            curCfg.presetName = "";
            renderPresetChips();
            renderAdvList();
            updateRowSummary();
            persistCfg();
          });
        });
      }

      function moveRow(enabledIndex, dir) {
        // advList 只列出「已勾选」栏，故需映射到 curCfg.rows（含未勾选）中的真实位置
        var enabledPos = [];
        for (var i = 0; i < curCfg.rows.length; i++) {
          if (curCfg.rows[i].enabled) enabledPos.push(i);
        }
        var to = enabledIndex + dir;
        if (enabledIndex < 0 || enabledIndex >= enabledPos.length || to < 0 || to >= enabledPos.length) return;
        var ia = enabledPos[enabledIndex];
        var ib = enabledPos[to];
        var tmp = curCfg.rows[ia];
        curCfg.rows[ia] = curCfg.rows[ib];
        curCfg.rows[ib] = tmp;
        curCfg.presetName = "";
        renderRows();
        renderPresetChips();
        renderAdvList();
        updateRowSummary();
        persistCfg();
      }

      function renderAdvList() {
        if (!advListEl) return;
        var enabled = curCfg.rows.filter(function (r) { return r.enabled; });
        if (!enabled.length) {
          advListEl.innerHTML = '<div class="muted-text">尚未勾选任何表头栏（导出时后端将兜底保留「管道桩号」一栏）。</div>';
          return;
        }
        var html = "";
        enabled.forEach(function (r, idx) {
          var def = ROW_DEF_MAP[r.key] || { h: 10, t: null };
          var phH = "自动(" + def.h + ")";
          var phT = "自动";
          var hv = (r.height_mm === null || r.height_mm === undefined) ? "" : String(r.height_mm);
          var tv = (r.text_height_mm === null || r.text_height_mm === undefined) ? "" : String(r.text_height_mm);
          var oh = (r.height_mm === null || r.height_mm === undefined) ? def.h : Number(r.height_mm);
          var ot = (r.text_height_mm === null || r.text_height_mm === undefined)
            ? (def.t || Math.min(2.5, oh * 0.5)) : Number(r.text_height_mm);
          var oversize = (isFinite(ot) && isFinite(oh) && oh > 0 && ot > oh * 0.72);
          html += '<div class="zdm-adv-row' + (oversize ? " is-oversize" : "") + '" data-adv="' + r.key + '">' +
            '<span class="zdm-adv-idx">' + (idx + 1) + '</span>' +
            '<span class="zdm-adv-name" title="' + escHtml(r.label) + '">' + escHtml(r.label) + '</span>' +
            '<input type="number" min="2" max="60" step="0.5" data-adv-h="' + r.key + '" value="' + escHtml(hv) + '" placeholder="' + escHtml(phH) + '" title="行高 (mm)，留空自动适配" />' +
            '<input type="number" min="0.5" max="20" step="0.1" data-adv-t="' + r.key + '" value="' + escHtml(tv) + '" placeholder="' + escHtml(phT) + '" title="字高 (mm)，留空自动适配" />' +
            '<span class="zdm-adv-move">' +
              '<button type="button" data-mv="up" data-idx="' + idx + '"' + (idx === 0 ? " disabled" : "") + ' title="上移">↑</button>' +
              '<button type="button" data-mv="down" data-idx="' + idx + '"' + (idx === enabled.length - 1 ? " disabled" : "") + ' title="下移">↓</button>' +
            '</span>' +
            '</div>' +
            (oversize ? '<div class="zdm-adv-tip">⚠「' + escHtml(r.label) + '」字高约为行高的 ' + (oh > 0 ? (ot / oh * 100).toFixed(0) : "--") + '%，建议 ≤ 72% 以免压线。</div>' : "");
        });
        advListEl.innerHTML = html;

        advListEl.querySelectorAll("input[data-adv-h]").forEach(function (el) {
          el.addEventListener("input", function () { onAdvNumInput(el, "height_mm"); });
          el.addEventListener("change", function () { onAdvNumInput(el, "height_mm", true); });
        });
        advListEl.querySelectorAll("input[data-adv-t]").forEach(function (el) {
          el.addEventListener("input", function () { onAdvNumInput(el, "text_height_mm"); });
          el.addEventListener("change", function () { onAdvNumInput(el, "text_height_mm", true); });
        });
        advListEl.querySelectorAll("button[data-mv]").forEach(function (btn) {
          btn.addEventListener("click", function () {
            moveRow(Number(btn.dataset.idx), btn.dataset.mv === "up" ? -1 : 1);
          });
        });
      }

      function onAdvNumInput(el, field, isCommit) {
        var key = el.dataset.advH || el.dataset.advT;
        var raw = el.value;
        var val = Number(raw);
        var norm = (raw === "" || raw === null || !isFinite(val) || val <= 0) ? null : val;
        curCfg.rows.forEach(function (r) { if (r.key === key) r[field] = norm; });
        if (isCommit) {
          // 提交时就近刷新该行「字高超行高 72%」黄色提示，不重建整表（避免打断输入焦点）
          var rowEl = advListEl ? advListEl.querySelector('[data-adv="' + key + '"]') : null;
          if (rowEl) {
            var def = ROW_DEF_MAP[key] || { h: 10, t: null };
            var row = null;
            curCfg.rows.forEach(function (r) { if (r.key === key) row = r; });
            if (row) {
              var oh = (row.height_mm === null || row.height_mm === undefined) ? def.h : Number(row.height_mm);
              var ot = (row.text_height_mm === null || row.text_height_mm === undefined)
                ? (def.t || Math.min(2.5, oh * 0.5)) : Number(row.text_height_mm);
              var oversize = (isFinite(ot) && isFinite(oh) && oh > 0 && ot > oh * 0.72);
              rowEl.classList.toggle("is-oversize", oversize);
              var nextEl = rowEl.nextElementSibling;
              if (nextEl && nextEl.classList.contains("zdm-adv-tip")) nextEl.remove();
              if (oversize) {
                var tip = document.createElement("div");
                tip.className = "zdm-adv-tip";
                tip.textContent = "⚠「" + row.label + "」字高约为行高的 " + (oh > 0 ? (ot / oh * 100).toFixed(0) : "--") + "%，建议 ≤ 72% 以免压线。";
                rowEl.parentNode.insertBefore(tip, rowEl.nextSibling);
              }
            }
          }
        }
        curCfg.presetName = "";
        updateRowSummary();
        persistCfg();
      }

      function computeHeaderTotal() {
        var total = 0;
        curCfg.rows.forEach(function (r) {
          if (!r.enabled) return;
          var def = ROW_DEF_MAP[r.key] || { h: 10 };
          var h = (r.height_mm === null || r.height_mm === undefined) ? def.h : Number(r.height_mm);
          if (!isFinite(h) || h <= 0) h = def.h;
          total += h;
        });
        return total;
      }

      function updateRowSummary() {
        if (!rowSummaryEl) return;
        var enabledCount = curCfg.rows.filter(function (r) { return r.enabled; }).length;
        var total = computeHeaderTotal();
        var paper = getCheckedValue("zdm-paper", "A2");
        var avail = paperUsableHeight(paper);
        var pct = avail > 0 ? (total / avail * 100) : 0;
        var warn = pct > 45;
        rowSummaryEl.classList.toggle("is-warn", warn);
        rowSummaryEl.textContent = "当前表头总高：" + total.toFixed(1) + " mm（约占所选 " + paper +
          " 图幅可用高度 " + pct.toFixed(1) + "%）· 已勾选 " + enabledCount + " 栏" +
          (warn ? " · ⚠ 已超 45%，建议精简栏位或压缩行高（不阻止导出）" : "");
      }

      function renderPresetChips() {
        if (!presetChipsEl) return;
        var custom = readCustomPresets();
        var html = "";
        BUILTIN_PRESETS.forEach(function (p) {
          var active = (curCfg.presetName === p.name) ? " is-active" : "";
          html += '<span class="zdm-preset-chip' + active + '" data-preset="' + escHtml(p.name) + '" data-builtin="1" title="内置预设（不可删除）">' +
            escHtml(p.name) + '</span>';
        });
        custom.forEach(function (p) {
          var active = (curCfg.presetName === p.name) ? " is-active" : "";
          html += '<span class="zdm-preset-chip' + active + '" data-preset="' + escHtml(p.name) + '" data-builtin="0" title="自定义预设">' +
            escHtml(p.name) +
            '<button type="button" class="zdm-chip-del" data-del-preset="' + escHtml(p.name) + '" title="删除该自定义预设">✕</button></span>';
        });
        presetChipsEl.innerHTML = html;

        presetChipsEl.querySelectorAll("[data-preset]").forEach(function (chip) {
          chip.addEventListener("click", function (ev) {
            if (ev.target && ev.target.getAttribute("data-del-preset")) return;
            var name = chip.dataset.preset;
            if (chip.dataset.builtin === "1") {
              var bp = null;
              BUILTIN_PRESETS.forEach(function (p) { if (p.name === name) bp = p; });
              if (!bp) return;
              var next = cfgFromPreset(bp);
              next.refHeadM = currentRefHeadDefault();
              applyCfg(next, bp.name);
              showToast("已切换内置预设：" + name, "success");
            } else {
              var cp = null;
              readCustomPresets().forEach(function (p) { if (p.name === name) cp = p; });
              if (!cp) return;
              applyCfg(cp, cp.name);
              showToast("已切换自定义预设：" + name, "success");
            }
          });
        });

        presetChipsEl.querySelectorAll("[data-del-preset]").forEach(function (btn) {
          btn.addEventListener("click", function (ev) {
            ev.stopPropagation();
            var name = btn.dataset.delPreset;
            var arr = readCustomPresets().filter(function (p) { return p.name !== name; });
            writeCustomPresets(arr);
            if (curCfg.presetName === name) curCfg.presetName = "";
            renderPresetChips();
            persistCfg();
            showToast("已删除自定义预设：" + name, "success");
          });
        });
      }

      function renderAll(rebuildRows) {
        renderCurves();
        if (rebuildRows !== false) renderRows();
        renderAdvList();
        updateRowSummary();
        renderPresetChips();
      }

      function collectProfileConfig() {
        return {
          curves: {
            ground_line: !!curCfg.curves.ground_line,
            pipe_line: !!curCfg.curves.pipe_line,
            dyn_hgl: !!curCfg.curves.dyn_hgl,
            static_hgl: !!curCfg.curves.static_hgl,
            ref_head_line: !!curCfg.curves.ref_head_line
          },
          rows: curCfg.rows.map(function (r) {
            return {
              key: r.key,
              enabled: !!r.enabled,
              height_mm: (r.height_mm === null || r.height_mm === undefined) ? null : Number(r.height_mm),
              text_height_mm: (r.text_height_mm === null || r.text_height_mm === undefined) ? null : Number(r.text_height_mm)
            };
          }),
          ref_head_m: Number(curCfg.refHeadM || 40),
          preset_name: curCfg.presetName || ""
        };
      }

      // 打开弹窗时恢复上次配置（含跨刷新记忆）
      function restoreLastCfg() {
        var saved = safeReadJson(LS_LAST_CFG, null);
        if (saved && (saved.rows || saved.curves)) {
          var cfg = sanitizeCfg({
            curves: saved.curves,
            rows: saved.rows,
            ref_head_m: saved.ref_head_m,
            presetName: saved.preset_name || ""
          });
          curCfg = cfg;
        } else {
          curCfg = buildDefaultCfg();
          curCfg.refHeadM = currentRefHeadDefault();
        }
        if (refHeadInput) refHeadInput.value = String(curCfg.refHeadM);
        renderAll(true);
      }

      if (refHeadInput) {
        refHeadInput.addEventListener("input", function () {
          var v = Number(refHeadInput.value);
          curCfg.refHeadM = (isFinite(v) && v >= 0) ? Math.min(500, v) : 0;
          curCfg.presetName = "";
          renderPresetChips();
          persistCfg();
        });
      }

      if (advToggle) {
        advToggle.addEventListener("click", function () {
          advOpen = !advOpen;
          advToggle.setAttribute("aria-expanded", advOpen ? "true" : "false");
          if (advBodyEl) advBodyEl.classList.toggle("hidden", !advOpen);
        });
      }

      var btnResetAuto = $("btn-zdm-reset-auto");
      if (btnResetAuto) {
        btnResetAuto.addEventListener("click", function () {
          curCfg.rows.forEach(function (r) {
            r.height_mm = null;
            r.text_height_mm = null;
          });
          curCfg.presetName = "";
          renderAdvList();
          renderPresetChips();
          updateRowSummary();
          persistCfg();
          showToast("已清空全部手动行高 / 字高，恢复自动适配", "success");
        });
      }

      var btnSavePreset = $("btn-zdm-save-preset");
      if (btnSavePreset) {
        btnSavePreset.addEventListener("click", function () {
          var name = presetNameInput ? String(presetNameInput.value || "").trim() : "";
          if (!name) {
            setStatus("请先输入自定义预设名称，再点击「另存为预设」。", true);
            if (presetNameInput) presetNameInput.focus();
            return;
          }
          name = name.slice(0, 24);
          if (isPresetNameTaken(name)) {
            setStatus("预设名称「" + name + "」已被内置或自定义预设占用，请换一个名称。", true);
            if (presetNameInput) presetNameInput.focus();
            return;
          }
          // 保存完整配置：已启用栏 + 其余 16 栏（关闭状态）一并记录，保证顺序与行高字高可完全复现
          var pack = {
            name: name,
            curves: Object.assign({}, curCfg.curves),
            rows: curCfg.rows.map(function (r) {
              return {
                key: r.key,
                label: r.label,
                enabled: !!r.enabled,
                height_mm: (r.height_mm === null || r.height_mm === undefined) ? null : Number(r.height_mm),
                text_height_mm: (r.text_height_mm === null || r.text_height_mm === undefined) ? null : Number(r.text_height_mm)
              };
            }),
            refHeadM: Number(curCfg.refHeadM || 40)
          };
          var arr = readCustomPresets();
          arr.push(pack);
          if (!writeCustomPresets(arr)) {
            setStatus("浏览器 localStorage 写入失败（可能处于隐私模式），预设未能持久化。", true);
            return;
          }
          curCfg.presetName = name;
          if (presetNameInput) presetNameInput.value = "";
          renderPresetChips();
          persistCfg();
          setStatus("", false);
          showToast("已保存自定义预设：" + name, "success");
        });
      }

      var btnResetDefault = $("btn-zdm-reset-default");
      if (btnResetDefault) {
        btnResetDefault.addEventListener("click", function () {
          var cfg = cfgFromPreset(BUILTIN_PRESETS[0]);
          cfg.refHeadM = currentRefHeadDefault();
          applyCfg(cfg, "标准版");
          showToast("已恢复默认（标准版）配置", "success");
        });
      }

      ["zdm-paper-a2", "zdm-paper-a3"].forEach(function (pid) {
        var el = $(pid);
        if (el) el.addEventListener("change", updateRowSummary);
      });

      restoreLastCfg();

      function getCheckedValue(radioName, fallback) {
        var el = modal.querySelector('input[name="' + radioName + '"]:checked');
        return el ? el.value : fallback;
      }

      function formatSizeText(sizeKb) {
        var kb = Number(sizeKb || 0);
        if (!isFinite(kb) || kb <= 0) return "--";
        if (kb >= 1024) return (kb / 1024).toFixed(2) + " MB";
        return kb.toFixed(1) + " KB";
      }

      function triggerDownloadUrl(url, filename) {
        var a = document.createElement("a");
        a.href = url;
        a.download = filename || "纵断面图.dwg";
        document.body.appendChild(a);
        a.click();
        document.body.removeChild(a);
      }

      function setStatus(msg, isError) {
        if (!statusBox) return;
        if (!msg) {
          statusBox.classList.add("hidden");
          statusBox.classList.remove("is-error");
          statusBox.textContent = "";
          return;
        }
        statusBox.textContent = msg;
        statusBox.classList.toggle("is-error", !!isError);
        statusBox.classList.remove("hidden");
      }

      function openZdmModal() {
        if (!BACKEND_AVAILABLE) {
          showToast("请在本地工作台模式下导出 CAD/DWG", "warn");
          return;
        }
        if (pathLabel) {
          pathLabel.textContent = state.profile
            ? (state.profile.root_node_number + " → " + state.profile.target_node_number)
            : "未选路径";
        }
        // 打开弹窗即恢复上次完整配置（localStorage 记忆），并刷新当前图幅下的表头总高提示
        try {
          restoreLastCfg();
          if (curCfg && (curCfg.refHeadM === null || curCfg.refHeadM === undefined || !isFinite(Number(curCfg.refHeadM)))) {
            curCfg.refHeadM = currentRefHeadDefault();
            if (refHeadInput) refHeadInput.value = String(curCfg.refHeadM);
          }
          updateRowSummary();
        } catch (_e) { /* 容错：记忆损坏时保持当前内存配置 */ }
        if (!isExporting) {
          setStatus("", false);
        }
        modal.classList.remove("hidden");
      }

      function closeZdmModal() {
        if (isExporting) {
          showToast("正在生成纵断面图纸，请稍候片刻…", "warn");
          return;
        }
        modal.classList.add("hidden");
      }

      btnOpen.addEventListener("click", openZdmModal);
      if (btnClose) btnClose.addEventListener("click", closeZdmModal);
      if (btnCancel) btnCancel.addEventListener("click", closeZdmModal);
      modal.addEventListener("click", function (ev) {
        if (ev.target === modal) closeZdmModal();
      });

      if (btnStart) {
        btnStart.addEventListener("click", async function () {
          if (isExporting) return;
          if (!BACKEND_AVAILABLE) {
            showToast("请在本地工作台模式下导出 CAD/DWG", "warn");
            return;
          }

          var scope = getCheckedValue("zdm-scope", "full_network");
          var paperSize = getCheckedValue("zdm-paper", "A2");
          var fmt = getCheckedValue("zdm-format", "dwg");
          var hScale = Number(hInput ? hInput.value : 2000);
          var vScale = Number(vInput ? vInput.value : 200);
          var autoAdjustV = $("zdm-auto-adjust-v") ? !!$("zdm-auto-adjust-v").checked : true;
          var cfgPayload = collectProfileConfig();
          var includeStaticHgl = !!cfgPayload.curves.static_hgl;

          // 校验：至少勾选一条图面曲线、至少勾选一栏表头
          var curveOn = Object.keys(cfgPayload.curves).filter(function (k) { return cfgPayload.curves[k]; });
          if (!curveOn.length) {
            setStatus("请至少勾选一条图面曲线（地面线 / 管道双线 / 动水压线 / 静水压线 / 水头参考线）。", true);
            return;
          }
          var rowOn = cfgPayload.rows.filter(function (r) { return r.enabled; });
          if (!rowOn.length) {
            setStatus("请至少勾选一栏表头数据栏。", true);
            return;
          }
          if (cfgPayload.curves.ref_head_line && !(cfgPayload.ref_head_m > 0)) {
            setStatus("已勾选「水头参考线」，请填写大于 0 的参考水头高度（m）。", true);
            if (refHeadInput) refHeadInput.focus();
            return;
          }

          if (!isFinite(hScale) || hScale < 10 || hScale > 100000) {
            setStatus("横向比例尺必须为 10 ~ 100000 之间的有效正数（例如 2000、1500）。", true);
            if (hInput) hInput.focus();
            return;
          }
          if (!isFinite(vScale) || vScale < 10 || vScale > 100000) {
            setStatus("竖向比例尺必须为 10 ~ 100000 之间的有效正数（例如 200、150）。", true);
            if (vInput) vInput.focus();
            return;
          }
          if (scope === "current_path" && (state.profileTargetIdx === null || state.profileTargetIdx === undefined)) {
            setStatus("请先在 3D 视口或末端下拉框中选中一个纵断面目标节点。", true);
            return;
          }

          var progressText = "";
          if (scope === "full_network") {
            progressText = fmt === "dwg"
              ? ("正在按全网图面序生成 " + paperSize + " 纵断面并转为原生 DWG，请稍候…")
              : ("正在按全网图面序生成 " + paperSize + " 纵断面 CAD DXF，请稍候…");
          } else {
            progressText = fmt === "dwg"
              ? ("正在生成当前路径 " + paperSize + " 纵断面并转为原生 DWG，请稍候…")
              : ("正在生成当前路径 " + paperSize + " 纵断面 CAD DXF，请稍候…");
          }

          isExporting = true;
          btnStart.disabled = true;
          btnStart.textContent = "生成中…";
          if (resultBox) resultBox.classList.add("hidden");
          setStatus(progressText, false);

          try {
            var reqBody = {
              scenario: buildScenarioPayload(),
              mode: state.mode,
              scope: scope,
              target_node_idx: state.profileTargetIdx,
              paper_size: paperSize,
              h_scale: hScale,
              v_scale: vScale,
              lock_v_scale: !autoAdjustV,
              include_static_hgl: includeStaticHgl,
              profile_config: cfgPayload,
              format: fmt
            };
            var resp = await fetch("/api/export/profile", {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify(reqBody)
            });
            var respText = await resp.text();
            var j = null;
            try { j = JSON.parse(respText); } catch (_e) { j = null; }
            if (!resp.ok || !j || j.ok === false || j.error) {
              var errMsg = (j && (j.error || j.detail || j.message)) || respText || ("HTTP " + resp.status);
              throw new Error(errMsg);
            }

            setStatus("", false);
            var rowCount = Number(j.row_count || 1);
            var sheetCount = Number(j.sheet_count || j.total_sheets || 1);
            var pipeCount = Number(j.pipe_count || 0);
            var uniqCount = Number(j.unique_pipe_count || pipeCount);
            var dupCount = Math.max(0, pipeCount - uniqCount);
            var sizeText = formatSizeText(j.size_kb);
            var actualFmt = String(j.format || fmt).toUpperCase();
            var isFallback = !!j.fallback_to_dxf;

            if (resultBox) {
              resultBox.classList.toggle("is-fallback", isFallback);
              resultBox.innerHTML =
                '<div class="zdm-result-head">' +
                  '<span>' + (isFallback ? "已自动降级生成标准 CAD DXF" : ("纵断面 " + escHtml(actualFmt) + " 生成成功")) + '</span>' +
                  '<span class="mini-tag ' + (isFallback ? "tag-warn" : "tag-ok") + '">' + escHtml(j.paper_size || paperSize) + ' · ' + escHtml(sizeText) + '</span>' +
                '</div>' +
                '<div class="zdm-result-stats">' +
                  '<span class="mini-tag tag-info">共 ' + rowCount + ' 行</span>' +
                  '<span class="mini-tag tag-info">共 ' + sheetCount + ' 幅图框</span>' +
                  '<span class="mini-tag tag-ok">总管段 ' + pipeCount + ' 段（校验 ' + dupCount + ' 重复）</span>' +
                  '<span class="mini-tag">H 1:' + escHtml(String(j.h_scale || hScale)) + ' / V 1:' + escHtml(String(j.v_scale || vScale)) + '</span>' +
                  '<span class="mini-tag">体积 ' + escHtml(sizeText) + '</span>' +
                '</div>' +
                '<div class="zdm-result-summary">' + escHtml(j.summary || "") + '</div>' +
                (isFallback && j.fallback_reason
                  ? '<div class="muted-text">降级说明：' + escHtml(j.fallback_reason) + '</div>'
                  : '') +
                '<div class="zdm-redownload-row">' +
                  '<span class="muted-text">文件：' + escHtml(j.file_name || "") + '</span>' +
                  (j.download_url
                    ? '<a class="btn btn-accent btn-sm zdm-redownload-link" href="' + escHtml(j.download_url) + '" download="' + escHtml(j.file_name || "") + '">重新下载 ' + escHtml(actualFmt) + '</a>'
                    : '') +
                '</div>';
              resultBox.classList.remove("hidden");
            }

            if (j.download_url) {
              triggerDownloadUrl(j.download_url, j.file_name);
            }
            showToast(
              isFallback
                ? ("已自动降级导出标准 DXF：" + (j.file_name || ""))
                : ("已生成并开始下载：" + (j.file_name || "")),
              isFallback ? "warn" : "success"
            );
          } catch (err) {
            setStatus("生成失败：" + (err && err.message ? err.message : String(err)), true);
            showToast("纵断面导出失败：" + (err && err.message ? err.message : String(err)), "error");
          } finally {
            isExporting = false;
            btnStart.disabled = false;
            btnStart.textContent = "开始生成并下载";
          }
        });
      }
    })();

    // 水平分隔条拖拽调整 3D/2D 高度比例
    var splitH = $("split-h");
    var draggingH = false;
    splitH.addEventListener("mousedown", function () { draggingH = true; document.body.style.cursor = "row-resize"; });
    window.addEventListener("mousemove", function (ev) {
      if (!draggingH) return;
      var colRect = $("left-col").getBoundingClientRect();
      var relY = ev.clientY - colRect.top;
      var pct = Math.max(30, Math.min(82, (relY / colRect.height) * 100));
      $("viewport-pane").style.height = pct.toFixed(1) + "%";
      handleResize();
    });
    window.addEventListener("mouseup", function () {
      if (draggingH) { draggingH = false; document.body.style.cursor = ""; }
    });

    // 右侧 4 标签页切换
    document.querySelectorAll("#right-tabs .tab-btn").forEach(function (btn) {
      btn.addEventListener("click", function () { switchRightTab(btn.dataset.tab); });
    });

    // 影响归因片区图层切换
    $("attr-zone-layer").addEventListener("change", renderAttributionTab);

    // 节点搜索定位
    var searchInp = $("node-search-input");
    var searchDrop = $("node-search-results");
    searchInp.addEventListener("input", function () {
      var q = searchInp.value.trim().toUpperCase();
      if (!q) { searchDrop.classList.add("hidden"); return; }
      var hits = state.bundle.nodes.filter(function (n) {
        return n.node_number.toUpperCase().indexOf(q) !== -1 || (n.well_type && n.well_type.indexOf(q) !== -1);
      }).slice(0, 15);
      if (!hits.length) {
        searchDrop.innerHTML = '<div class="search-item muted-text">未找到匹配节点</div>';
      } else {
        searchDrop.innerHTML = hits.map(function (n) {
          return '<div class="search-item" data-ni="' + n.idx + '"><strong>' + escHtml(n.node_number) + '</strong><span class="muted-text">' + escHtml(n.well_type) + ' · ' + n.final_elev.toFixed(1) + 'm</span></div>';
        }).join("");
        searchDrop.querySelectorAll(".search-item[data-ni]").forEach(function (it) {
          it.addEventListener("click", function () {
            selectNode(Number(it.dataset.ni), true);
            searchDrop.classList.add("hidden");
            searchInp.value = state.bundle.nodes[Number(it.dataset.ni)].node_number;
          });
        });
      }
      searchDrop.classList.remove("hidden");
    });
    document.addEventListener("click", function (ev) {
      if (!ev.target.closest(".search-wrap")) searchDrop.classList.add("hidden");
    });

    // 全局参数折叠 & 编辑
    $("global-params-toggle").addEventListener("click", function () {
      $("global-params-body").classList.toggle("hidden");
    });
    var gpMap = [
      ["gp-start-hgl", "start_hgl_m"],
      ["gp-ch", "ch"],
      ["gp-cover", "cover_m"],
      ["gp-kh", "kh"],
      ["gp-pthresh", "pressure_threshold_m"],
      ["gp-local-coeff", "local_coeff"]
    ];
    gpMap.forEach(function (pair) {
      $(pair[0]).addEventListener("change", function (ev) {
        var val = parseFloat(ev.target.value);
        if (!Number.isFinite(val)) return;
        var baseVal = Number(state.bundle.params[pair[1]]);
        if (Math.abs(val - baseVal) <= 1e-12) delete state.scenario.global_params[pair[1]];
        else state.scenario.global_params[pair[1]] = val;
        recomputeAll(true);
      });
    });

    // 节点 PRV 编辑
    $("ed-prv-mode").addEventListener("change", updatePrvValLabel);
    $("btn-apply-prv").addEventListener("click", function () {
      var ni = state.selectedNodeIdx;
      if (ni === null) return;
      var m = $("ed-prv-mode").value;
      var v = parseFloat($("ed-prv-val").value);
      if (m === "none") {
        delete state.scenario.node_prvs[ni];
        delete state.scenario.node_prvs[String(ni)];
      } else {
        if (!Number.isFinite(v)) { showToast("请输入有效的减压设定数值", "error"); return; }
        state.scenario.node_prvs[ni] = { mode: m, value: v };
      }
      recomputeAll(true);
      showToast("已更新节点 " + state.bundle.nodes[ni].node_number + " 减压配置", "success");
    });
    $("btn-clear-prv").addEventListener("click", function () {
      var ni = state.selectedNodeIdx;
      if (ni === null) return;
      delete state.scenario.node_prvs[ni];
      delete state.scenario.node_prvs[String(ni)];
      recomputeAll(false);
      showToast("已移除节点减压设施", "success");
    });

    // 节点户数微调
    function applyNodeHh(newVal) {
      var ni = state.selectedNodeIdx;
      if (ni === null) return;
      var iv = Math.max(0, parseInt(newVal, 10) || 0);
      var baseHh = parseInt(state.bundle.topology.node_hh[String(ni)] || 0, 10);
      if (iv === baseHh) {
        delete state.scenario.node_hh_overrides[ni];
        delete state.scenario.node_hh_overrides[String(ni)];
      } else {
        state.scenario.node_hh_overrides[ni] = iv;
      }
      recomputeAll(true);
    }
    $("ed-node-hh").addEventListener("change", function (ev) { applyNodeHh(ev.target.value); });
    $("btn-hh-minus").addEventListener("click", function () { applyNodeHh(Number($("ed-node-hh").value) - 1); });
    $("btn-hh-plus").addEventListener("click", function () { applyNodeHh(Number($("ed-node-hh").value) + 1); });
    $("btn-hh-plus5").addEventListener("click", function () { applyNodeHh(Number($("ed-node-hh").value) + 5); });
    $("btn-hh-reset").addEventListener("click", function () {
      var ni = state.selectedNodeIdx;
      if (ni === null) return;
      delete state.scenario.node_hh_overrides[ni];
      delete state.scenario.node_hh_overrides[String(ni)];
      recomputeAll(false);
    });
    $("btn-set-profile-target").addEventListener("click", function () {
      if (state.selectedNodeIdx !== null) setProfileTarget(state.selectedNodeIdx);
    });

    // 管段 De / SDR 编辑 + 批量支线应用
    $("btn-apply-pipe").addEventListener("click", function () {
      var pi = state.selectedPipePi;
      if (pi === null) return;
      var newDe = parseInt($("ed-pipe-de").value, 10);
      var newSdr = $("ed-pipe-sdr").value.trim();
      var baseDe = state.pipeByPi[pi].de;
      var ov = {};
      if (newDe !== baseDe) ov.de = newDe;
      if (newSdr) ov.sdr_manual = newSdr;
      if (Object.keys(ov).length === 0) delete state.scenario.pipe_overrides[pi];
      else state.scenario.pipe_overrides[pi] = ov;
      recomputeAll(true);
      showToast("已更新管段参数 (De" + newDe + (newSdr ? (" / " + newSdr) : "") + ")", "success");
    });

    $("btn-apply-branch-de").addEventListener("click", function () {
      var pi = state.selectedPipePi;
      if (pi === null) return;
      var lineName = state.pipeByPi[pi].line_name;
      var newDe = parseInt($("ed-pipe-de").value, 10);
      var cnt = 0;
      state.bundle.pipes.forEach(function (p) {
        if (p.line_name === lineName) {
          var curOv = Object.assign({}, state.scenario.pipe_overrides[p.pi] || {});
          if (newDe === p.de) delete curOv.de;
          else curOv.de = newDe;
          if (Object.keys(curOv).length === 0) delete state.scenario.pipe_overrides[p.pi];
          else state.scenario.pipe_overrides[p.pi] = curOv;
          cnt++;
        }
      });
      recomputeAll(true);
      showToast("已将 De" + newDe + " 批量应用至支线 [" + lineName + "] 全部 " + cnt + " 条管段", "success");
    });

    $("chk-pipe-wh-sel").addEventListener("change", function (ev) {
      var pi = state.selectedPipePi;
      if (pi === null) return;
      if (ev.target.checked) state.whManualPipes.add(pi);
      else state.whManualPipes.delete(pi);
      recomputeAll(false);
    });

    // 片区管理 Tab
    document.querySelectorAll("#zone-layer-tabs .seg-btn").forEach(function (btn) {
      btn.addEventListener("click", function () {
        state.activeZoneLayerTab = btn.dataset.zlayer;
        syncZoneLayerButtons();
        renderZonesTab();
      });
    });
    $("btn-clear-zone-hl").addEventListener("click", function () {
      state.highlightedZoneIds.clear();
      updateAll3DVisuals();
      renderZonesTab();
    });
    $("btn-import-zones").addEventListener("click", handleImportZones);

    // 水锤初筛 Tab
    $("wh-scope").addEventListener("change", function (ev) {
      state.whScope = ev.target.value;
      recomputeAll(false);
    });
    $("wh-ep").addEventListener("change", function (ev) {
      var v = parseFloat(ev.target.value);
      if (v > 0) { state.whParams.ep_mpa = v; recomputeAll(false); }
    });
    $("wh-kw").addEventListener("change", function (ev) {
      var v = parseFloat(ev.target.value);
      if (v > 0) { state.whParams.kw_gpa = v; recomputeAll(false); }
    });
    $("wh-tclose").addEventListener("change", function (ev) {
      var v = parseFloat(ev.target.value);
      if (v > 0) state.whValveClosureS = v;
    });
    $("btn-wh-add-path").addEventListener("click", function () {
      var cur = state.profileTargetIdx;
      var added = 0;
      while (cur !== null && state.parentEdge[cur] !== null) {
        var pe = state.parentEdge[cur];
        state.whManualPipes.add(pe[1]);
        added++;
        cur = pe[0];
      }
      state.whScope = "selected_pipes";
      $("wh-scope").value = "selected_pipes";
      recomputeAll(false);
      showToast("已将当前路径 " + added + " 条管段加入水锤勾选集合", "success");
    });
    $("btn-wh-clear-sel").addEventListener("click", function () {
      state.whManualPipes.clear();
      recomputeAll(false);
    });
    $("btn-export-moc").addEventListener("click", handleExportMocPackage);

    // 绑定 GB/T 50265-2022 阀间水锤 MOC、双图切换与节点阀门井快捷入口事件
    bindWaterHammerMocEvents();
  }

  function switchRightTab(tabName) {
    document.querySelectorAll("#right-tabs .tab-btn").forEach(function (b) {
      b.classList.toggle("active", b.dataset.tab === tabName);
    });
    document.querySelectorAll("#right-panel .tab-pane").forEach(function (p) {
      p.classList.toggle("active", p.id === "tab-" + tabName);
    });
    if (tabName === "waterhammer") {
      updateWhSegmentDropdowns(false);
      updateWhSegmentMetaUI();
      updateHammerTypeBadge();
      if (BACKEND_AVAILABLE && !state.whBatchLoadedOnce && !state.whBatchLoading) {
        runBatchValveScreening(true);
      }
    }
  }

  // =========================================================================
  // 12. GB/T 50265-2022 阀间水锤 MOC 交互、双图瞬态可视化与 3D 联动引擎
  // =========================================================================
  var OFFLINE_MOC_MSG = "完整 MOC 特征线法求解与水锤计算书导出请在本地工作台模式下使用";

  function isValveWellNode(nd) {
    if (!nd) return false;
    var wt = String(nd.well_type || "").trim();
    var nn = String(nd.node_number || "").trim().toUpperCase();
    return wt.indexOf("阀门") !== -1 || nn.indexOf("JSFM") === 0;
  }

  function buildValveWellIndex() {
    state.whValveWells = [];
    state.whValveMap = Object.create(null);
    if (!state.bundle || !state.bundle.nodes || !state.bundle.nodes.length) return;

    var nodes = state.bundle.nodes;
    var nNodes = nodes.length;
    var rootIdx = (state.bundle.topology && state.bundle.topology.root_idx !== undefined)
      ? state.bundle.topology.root_idx
      : 0;

    // BFS 顺序遍历树拓扑
    var bfs = [];
    var visited = new Uint8Array(nNodes);
    var queue = [rootIdx];
    visited[rootIdx] = 1;
    for (var qi = 0; qi < queue.length; qi++) {
      var u = queue[qi];
      bfs.push(u);
      var ch = state.children[u] || [];
      for (var ci = 0; ci < ch.length; ci++) {
        var v = ch[ci][0];
        if (!visited[v]) {
          visited[v] = 1;
          queue.push(v);
        }
      }
    }

    var isVw = new Uint8Array(nNodes);
    for (var i = 0; i < nNodes; i++) {
      isVw[i] = isValveWellNode(nodes[i]) ? 1 : 0;
    }

    // 自底向上统计全部下游可达阀门井 & 直接相邻下游阀门井
    var allDown = new Array(nNodes);
    var dirDown = new Array(nNodes);
    for (var ri = bfs.length - 1; ri >= 0; ri--) {
      var cur = bfs[ri];
      var aList = [];
      var dList = [];
      var kids = state.children[cur] || [];
      for (var k = 0; k < kids.length; k++) {
        var kv = kids[k][0];
        if (isVw[kv]) {
          aList.push(kv);
          dList.push(kv);
          if (allDown[kv]) aList = aList.concat(allDown[kv]);
        } else {
          if (allDown[kv]) aList = aList.concat(allDown[kv]);
          if (dirDown[kv]) dList = dList.concat(dirDown[kv]);
        }
      }
      allDown[cur] = aList;
      dirDown[cur] = dList;
    }

    // 自顶向下记录每个阀门井的最近上游阀门井
    var upVw = new Array(nNodes);
    for (var ui = 0; ui < nNodes; ui++) upVw[ui] = null;
    var stack = [[rootIdx, null]];
    while (stack.length) {
      var pair = stack.pop();
      var nodeU = pair[0];
      var lastV = pair[1];
      var nextV = lastV;
      if (isVw[nodeU]) {
        upVw[nodeU] = lastV;
        nextV = nodeU;
      }
      var kidsU = state.children[nodeU] || [];
      for (var j = kidsU.length - 1; j >= 0; j--) {
        stack.push([kidsU[j][0], nextV]);
      }
    }

    for (var bi = 0; bi < bfs.length; bi++) {
      var ni = bfs[bi];
      if (!isVw[ni]) continue;
      var nd = nodes[ni];
      var rec = {
        node_idx: ni,
        node_number: String(nd.node_number || ("N" + ni)),
        well_type: String(nd.well_type || "阀门井"),
        upstream_valve_idx: upVw[ni],
        direct_downstream_valve_idxs: dirDown[ni] || [],
        downstream_valve_idxs: allDown[ni] || []
      };
      state.whValveWells.push(rec);
      state.whValveMap[ni] = rec;
    }

    // 默认选中首个存在下游阀门井的相邻段（如 JSFM-1 -> 最近下游阀门井）
    var defUp = null;
    var defDown = null;
    for (var vi = 0; vi < state.whValveWells.length; vi++) {
      var vw = state.whValveWells[vi];
      if (vw.direct_downstream_valve_idxs.length > 0) {
        defUp = vw.node_idx;
        defDown = vw.direct_downstream_valve_idxs[0];
        break;
      }
    }
    state.whUpValveIdx = defUp;
    state.whDownValveIdx = defDown;
    updateWhSegmentDropdowns(true);
  }

  function computeLocalValveSegmentMeta(upIdx, downIdx) {
    if (upIdx === null || downIdx === null || !state.bundle || !state.hydDyn) return null;
    var nodes = state.bundle.nodes;
    if (!nodes[upIdx] || !nodes[downIdx]) return null;
    if (!isValveWellNode(nodes[upIdx]) || !isValveWellNode(nodes[downIdx])) return null;
    if (upIdx === downIdx) return null;

    var revNodes = [downIdx];
    var revPis = [];
    var cur = downIdx;
    var found = false;
    while (state.parentEdge[cur] !== null) {
      var pe = state.parentEdge[cur];
      revPis.push(pe[1]);
      revNodes.push(pe[0]);
      if (pe[0] === upIdx) {
        found = true;
        break;
      }
      cur = pe[0];
    }
    if (!found || revPis.length === 0) return null;

    revNodes.reverse();
    revPis.reverse();

    var totalLen = 0;
    var trSum = 0;
    var lastVel = 0;
    var lastQ = 0;
    var lastA = 0;
    var minPn = Infinity;
    var g = 9.81;

    for (var i = 0; i < revPis.length; i++) {
      var pi = revPis[i];
      var ph = state.hydDyn.pipe_hyd[pi];
      if (!ph) continue;
      var cl = Number(ph.center_len || 0);
      var a = Solver.computeWaveSpeed(Number(ph.di_mm), Number(ph.wall), state.whParams);
      totalLen += cl;
      if (a > 1e-6) trSum += (2.0 * cl / a);
      lastVel = Number(ph.vel || 0);
      lastQ = Number(ph.q_ls || 0);
      lastA = a;
      var pnMap = { "SDR11": 160, "SDR13.6": 125, "SDR17": 100, "SDR21": 80, "SDR26": 60 };
      var pnM = pnMap[String(ph.sdr || "SDR17")] || 100;
      if (pnM < minPn) minPn = pnM;
    }

    var nhUp = state.hydDyn.node_hyd[upIdx];
    var nhDown = state.hydDyn.node_hyd[downIdx];
    return {
      up_valve_idx: upIdx,
      up_valve_number: nodes[upIdx].node_number,
      down_valve_idx: downIdx,
      down_valve_number: nodes[downIdx].node_number,
      pipe_pis: revPis,
      pipe_count: revPis.length,
      node_idxs: revNodes,
      total_length_m: totalLen,
      phase_time_tr_s: trSum,
      valve_steady_vel_ms: lastVel,
      valve_steady_q_ls: lastQ,
      joukowsky_dh_m: (lastA * lastVel) / g,
      steady_fh_up_m: nhUp ? Number(nhUp.fh) : 0,
      steady_fh_down_m: nhDown ? Number(nhDown.fh_in) : 0,
      min_pn_m: Number.isFinite(minPn) ? minPn : 100
    };
  }

  function updateWhSegmentDropdowns(resetDownIfNeeded) {
    var upSel = $("wh-up-valve");
    var cntEl = $("wh-vw-count");
    if (!upSel) return;
    var vws = state.whValveWells || [];
    if (cntEl) cntEl.textContent = String(vws.length);

    if (!vws.length) {
      upSel.innerHTML = '<option value="">全网无阀门井节点</option>';
      if ($("wh-down-valve")) $("wh-down-valve").innerHTML = '<option value="">无可用下游阀门井</option>';
      state.whActiveSeg = null;
      updateWhSegmentMetaUI();
      return;
    }

    upSel.innerHTML = vws.map(function (vw) {
      var dCnt = vw.downstream_valve_idxs.length;
      var suffix = dCnt > 0 ? (" (下游" + dCnt + "座)") : " (末端阀门井)";
      var sel = (vw.node_idx === state.whUpValveIdx) ? " selected" : "";
      return '<option value="' + vw.node_idx + '"' + sel + '>' + escHtml(vw.node_number + suffix) + '</option>';
    }).join("");

    if (state.whUpValveIdx === null || !state.whValveMap[state.whUpValveIdx]) {
      state.whUpValveIdx = vws[0].node_idx;
      upSel.value = String(state.whUpValveIdx);
    }
    updateWhDownValveOptions(resetDownIfNeeded);
  }

  function updateWhDownValveOptions(keepCurrentIfValid) {
    var downSel = $("wh-down-valve");
    if (!downSel) return;
    var upRec = state.whValveMap[state.whUpValveIdx];
    if (!upRec || !upRec.downstream_valve_idxs.length) {
      downSel.innerHTML = '<option value="">该阀门井下游无拓扑可达阀门井</option>';
      state.whDownValveIdx = null;
      state.whActiveSeg = null;
      updateWhSegmentMetaUI();
      updateHammerTypeBadge();
      return;
    }

    var dirSet = new Set(upRec.direct_downstream_valve_idxs);
    var reach = upRec.downstream_valve_idxs;
    if (!keepCurrentIfValid || reach.indexOf(state.whDownValveIdx) === -1) {
      state.whDownValveIdx = upRec.direct_downstream_valve_idxs.length > 0
        ? upRec.direct_downstream_valve_idxs[0]
        : reach[0];
    }

    downSel.innerHTML = reach.map(function (dni) {
      var nd = state.bundle.nodes[dni];
      var tag = dirSet.has(dni) ? " ★相邻" : " (跨段)";
      var sel = (dni === state.whDownValveIdx) ? " selected" : "";
      return '<option value="' + dni + '"' + sel + '>' + escHtml(nd.node_number + tag) + '</option>';
    }).join("");

    state.whActiveSeg = computeLocalValveSegmentMeta(state.whUpValveIdx, state.whDownValveIdx);
    updateWhSegmentMetaUI();
    updateHammerTypeBadge();
  }

  function updateWhSegmentMetaUI() {
    var seg = state.whActiveSeg;
    if (!seg) {
      if ($("wh-seg-len")) $("wh-seg-len").textContent = "--";
      if ($("wh-seg-pipes")) $("wh-seg-pipes").textContent = "--";
      if ($("wh-seg-tr")) $("wh-seg-tr").textContent = "--";
      if ($("wh-seg-vq")) $("wh-seg-vq").textContent = "--";
      return;
    }
    $("wh-seg-len").textContent = seg.total_length_m.toFixed(1) + " m";
    $("wh-seg-pipes").textContent = seg.pipe_count + " 段";
    $("wh-seg-tr").textContent = seg.phase_time_tr_s.toFixed(3) + " s";
    $("wh-seg-vq").textContent = seg.valve_steady_vel_ms.toFixed(2) + " m/s · " + seg.valve_steady_q_ls.toFixed(2) + " L/s";
  }

  function updateHammerTypeBadge() {
    var badge = $("wh-hammer-type-badge");
    var lbl = $("wh-action-time-label");
    if (!badge) return;
    var op = state.whMocCfg.operation;
    var ts = Number(state.whMocCfg.actionTimeS || 0);
    var tr = state.whActiveSeg ? Number(state.whActiveSeg.phase_time_tr_s || 0) : 0;

    if (lbl) {
      lbl.textContent = op === "close" ? "关阀总历时 Ts (s)" : "开阀总历时 To (s)";
    }
    if (op === "open") {
      badge.className = "mini-tag tag-open";
      badge.textContent = tr > 0
        ? (ts <= tr + 1e-9 ? "开阀降压波 (快开 To ≤ Tr)" : "开阀降压波 (缓开 To > Tr)")
        : "开阀降压波";
    } else if (!state.whActiveSeg) {
      badge.className = "mini-tag";
      badge.textContent = "请选择阀间段";
    } else if (ts <= tr + 1e-9) {
      badge.className = "mini-tag tag-danger";
      badge.textContent = "直接水锤 (Ts ≤ Tr=" + tr.toFixed(2) + "s)";
    } else {
      badge.className = "mini-tag tag-info";
      badge.textContent = "间接水锤 (Ts > Tr=" + tr.toFixed(2) + "s)";
    }
  }

  function refreshWhActiveSegmentAfterRecompute() {
    if (state.whUpValveIdx !== null && state.whDownValveIdx !== null) {
      state.whActiveSeg = computeLocalValveSegmentMeta(state.whUpValveIdx, state.whDownValveIdx);
    }
    updateWhSegmentMetaUI();
    updateHammerTypeBadge();
  }

  // -------------------------------------------------------------------------
  // 12.1 3D 视口联动高亮水锤段 + 操作阀环 + 极值球标
  // -------------------------------------------------------------------------
  function sampleWhSegment3D(pipePis, targetSta) {
    if (!pipePis || !pipePis.length || !state.bundle) return null;
    var cumSta = 0;
    var lastPt = null;
    for (var i = 0; i < pipePis.length; i++) {
      var pm = state.pipeByPi[pipePis[i]];
      if (!pm || !pm.local_pipe_pts || pm.local_pipe_pts.length < 2) continue;
      var pts = pm.local_pipe_pts;
      var segLen = Number(pm.center_len || 0);
      if (targetSta <= cumSta + segLen + 1e-6 || i === pipePis.length - 1) {
        var frac = segLen > 1e-6 ? Math.max(0, Math.min(1, (targetSta - cumSta) / segLen)) : 0;
        // 沿折点累计三维弧长插值
        var lens = [0];
        var tot = 0;
        for (var j = 1; j < pts.length; j++) {
          var dx = pts[j][0] - pts[j - 1][0];
          var dy = pts[j][1] - pts[j - 1][1];
          var dz = pts[j][2] - pts[j - 1][2];
          tot += Math.sqrt(dx * dx + dy * dy + dz * dz);
          lens.push(tot);
        }
        var aim = frac * tot;
        for (var k = 1; k < lens.length; k++) {
          if (aim <= lens[k] + 1e-6 || k === lens.length - 1) {
            var span = lens[k] - lens[k - 1];
            var t = span > 1e-6 ? Math.max(0, Math.min(1, (aim - lens[k - 1]) / span)) : 0;
            return [
              pts[k - 1][0] + (pts[k][0] - pts[k - 1][0]) * t,
              pts[k - 1][1] + (pts[k][1] - pts[k - 1][1]) * t,
              pts[k - 1][2] + (pts[k][2] - pts[k - 1][2]) * t
            ];
          }
        }
      }
      cumSta += segLen;
      lastPt = pts[pts.length - 1];
    }
    return lastPt;
  }

  function setWaterHammerFocus3D(enabled, doFlyCamera) {
    state.whFocus3D = !!enabled && !!state.whActiveSeg;
    if (state.whFocus3D && state.sensitivityRes) {
      state.sensitivityRes = null;
      if ($("sensitivity-banner")) $("sensitivity-banner").classList.add("hidden");
    }
    updateAll3DVisuals();
    if (state.whFocus3D && doFlyCamera && state.whActiveSeg && state.whActiveSeg.node_idxs.length) {
      focusOnNodesBox(state.whActiveSeg.node_idxs);
    }
  }

  function updateWaterHammer3D() {
    if (!gfx.whOverlayGroup) return;
    clearGroup(gfx.whOverlayGroup);
    gfx.whTagPositions = { valve: null, max: null, min: null };

    var banner = $("wh-focus-banner");
    var btnFocus = $("btn-wh-focus-3d");
    var btnChartFocus = $("btn-wh-chart-focus3d");
    var active = state.whFocus3D && state.whActiveSeg;

    if (btnFocus) {
      btnFocus.classList.toggle("btn-primary", !!active);
      btnFocus.textContent = active ? "退出3D聚焦" : "3D水锤段聚焦";
    }
    if (btnChartFocus) {
      btnChartFocus.classList.toggle("btn-primary", !!active);
      btnChartFocus.textContent = active ? "退出3D聚焦" : "3D聚焦本段";
    }
    if (!active) {
      if (banner) banner.classList.add("hidden");
      updateWh3DTags();
      return;
    }

    var seg = state.whActiveSeg;
    if (banner) {
      $("wh-focus-banner-text").textContent =
        "水锤段 3D 聚焦：" + seg.up_valve_number + " → " + seg.down_valve_number +
        "（长 " + seg.total_length_m.toFixed(0) + "m · Tr=" + seg.phase_time_tr_s.toFixed(2) + "s）";
      banner.classList.remove("hidden");
    }

    var zEx = state.zExag;
    var nodes = state.bundle.nodes;

    // 1) 上游阀门井青色起点环
    var ndUp = nodes[seg.up_valve_idx];
    if (ndUp) {
      var pUp = localToThree(ndUp.local_ground[0], ndUp.local_ground[1], ndUp.local_ground[2] + NODE_VISUAL_Z_OFFSET, zEx);
      var upRingGeo = new THREE.TorusGeometry(15, 2.5, 10, 24);
      upRingGeo.rotateX(Math.PI / 2);
      var upRing = new THREE.Mesh(upRingGeo, new THREE.MeshBasicMaterial({ color: 0x38bdf8 }));
      upRing.position.set(pUp.x, pUp.y + 8, pUp.z);
      gfx.whOverlayGroup.add(upRing);
    }

    // 2) 下游操作阀门井醒目紫/橙双标记环
    var ndDown = nodes[seg.down_valve_idx];
    if (ndDown) {
      var pDn = localToThree(ndDown.local_ground[0], ndDown.local_ground[1], ndDown.local_ground[2] + NODE_VISUAL_Z_OFFSET, zEx);
      var outerGeo = new THREE.TorusGeometry(20, 3.2, 10, 28);
      outerGeo.rotateX(Math.PI / 2);
      var outerMesh = new THREE.Mesh(outerGeo, new THREE.MeshBasicMaterial({ color: 0xa855f7 }));
      outerMesh.position.set(pDn.x, pDn.y + 10, pDn.z);
      gfx.whOverlayGroup.add(outerMesh);

      var innerGeo = new THREE.TorusGeometry(13, 2.4, 10, 24);
      innerGeo.rotateX(Math.PI / 2);
      var innerMesh = new THREE.Mesh(innerGeo, new THREE.MeshBasicMaterial({ color: 0xf97316 }));
      innerMesh.position.set(pDn.x, pDn.y + 16, pDn.z);
      gfx.whOverlayGroup.add(innerMesh);

      var pinGeo = new THREE.CylinderGeometry(1.8, 1.8, 65, 8);
      var pinMesh = new THREE.Mesh(pinGeo, new THREE.MeshBasicMaterial({ color: 0xc084fc, transparent: true, opacity: 0.78 }));
      pinMesh.position.set(pDn.x, pDn.y + 42, pDn.z);
      gfx.whOverlayGroup.add(pinMesh);

      gfx.whTagPositions.valve = {
        pos: new THREE.Vector3(pDn.x, pDn.y + 78, pDn.z),
        text: "⚙ 操作阀 " + seg.down_valve_number
      };
    }

    // 3) 若当前 MOC 结果匹配此水锤段，标注全段最高压桩号与最低压桩号 3D 极值球标
    var moc = state.whMocRes;
    if (
      moc && moc.segment && moc.metrics &&
      moc.segment.up_valve_idx === seg.up_valve_idx &&
      moc.segment.down_valve_idx === seg.down_valve_idx
    ) {
      var maxSta = Number(moc.metrics.max_fh_station_m || 0);
      var minSta = Number(moc.metrics.min_fh_station_m || 0);

      var maxLoc = sampleWhSegment3D(seg.pipe_pis, maxSta);
      if (maxLoc) {
        var pMax = localToThree(maxLoc[0], maxLoc[1], maxLoc[2] + PIPE_VISUAL_Z_OFFSET, zEx);
        var sMax = new THREE.Mesh(
          new THREE.SphereGeometry(9.5, 16, 14),
          new THREE.MeshBasicMaterial({ color: 0xef4444 })
        );
        sMax.position.set(pMax.x, pMax.y + 42, pMax.z);
        gfx.whOverlayGroup.add(sMax);

        var lineMax = new THREE.Mesh(
          new THREE.CylinderGeometry(1.4, 1.4, 42, 8),
          new THREE.MeshBasicMaterial({ color: 0xf87171 })
        );
        lineMax.position.set(pMax.x, pMax.y + 21, pMax.z);
        gfx.whOverlayGroup.add(lineMax);

        gfx.whTagPositions.max = {
          pos: new THREE.Vector3(pMax.x, pMax.y + 56, pMax.z),
          text: "▲ 最高压 " + Number(moc.metrics.max_fh_m).toFixed(1) + "m (" + formatStation(maxSta) + ")"
        };
      }

      var minLoc = sampleWhSegment3D(seg.pipe_pis, minSta);
      if (minLoc) {
        var pMin = localToThree(minLoc[0], minLoc[1], minLoc[2] + PIPE_VISUAL_Z_OFFSET, zEx);
        var liftY = Math.abs(maxSta - minSta) < 15 ? 74 : 42;
        var sMin = new THREE.Mesh(
          new THREE.SphereGeometry(9.5, 16, 14),
          new THREE.MeshBasicMaterial({ color: 0x22d3ee })
        );
        sMin.position.set(pMin.x, pMin.y + liftY, pMin.z);
        gfx.whOverlayGroup.add(sMin);

        var lineMin = new THREE.Mesh(
          new THREE.CylinderGeometry(1.4, 1.4, liftY, 8),
          new THREE.MeshBasicMaterial({ color: 0x38bdf8 })
        );
        lineMin.position.set(pMin.x, pMin.y + liftY * 0.5, pMin.z);
        gfx.whOverlayGroup.add(lineMin);

        gfx.whTagPositions.min = {
          pos: new THREE.Vector3(pMin.x, pMin.y + liftY + 14, pMin.z),
          text: "▼ 最低压 " + Number(moc.metrics.min_fh_m).toFixed(1) + "m (" + formatStation(minSta) + ")"
        };
      }
    }

    updateWh3DTags();
  }

  function updateWh3DTags() {
    var specs = [
      ["valve", "wh-valve-3d-tag"],
      ["max", "wh-max-3d-tag"],
      ["min", "wh-min-3d-tag"]
    ];
    if (!gfx.camera || !gfx.container) {
      specs.forEach(function (sp) { var el = $(sp[1]); if (el) el.classList.add("hidden"); });
      return;
    }
    var w = gfx.container.clientWidth || 800;
    var h = gfx.container.clientHeight || 500;
    var proj = new THREE.Vector3();
    for (var i = 0; i < specs.length; i++) {
      var key = specs[i][0];
      var el = $(specs[i][1]);
      var info = gfx.whTagPositions ? gfx.whTagPositions[key] : null;
      if (!el) continue;
      if (!info || !state.whFocus3D) {
        el.classList.add("hidden");
        continue;
      }
      proj.copy(info.pos).project(gfx.camera);
      if (proj.z < -1 || proj.z > 1) {
        el.classList.add("hidden");
        continue;
      }
      var sx = (proj.x * 0.5 + 0.5) * w;
      var sy = (-proj.y * 0.5 + 0.5) * h - 8;
      if (sx < 12 || sx > w - 12 || sy < 16 || sy > h - 12) {
        el.classList.add("hidden");
        continue;
      }
      el.textContent = info.text;
      el.style.left = sx.toFixed(1) + "px";
      el.style.top = sy.toFixed(1) + "px";
      el.classList.remove("hidden");
    }
  }

  // -------------------------------------------------------------------------
  // 12.2 全网相邻阀间水锤排查 & 单段 MOC 仿真 API 交互
  // -------------------------------------------------------------------------
  function buildWhSimPayload() {
    var cfg = state.whMocCfg;
    var hasProt = cfg.closureMode === "two_stage" || cfg.airValveEnabled || cfg.reliefValveEnabled;
    var payload = {
      scenario: buildScenarioPayload(),
      mode: state.mode,
      up_valve_idx: state.whUpValveIdx,
      down_valve_idx: state.whDownValveIdx,
      wh_params: state.whParams,
      operation: cfg.operation,
      action_time_s: cfg.actionTimeS,
      close_time_s: cfg.actionTimeS,
      closure_mode: cfg.closureMode,
      stage1_time_ratio: cfg.stage1TimeRatio,
      stage1_tau: cfg.stage1Tau,
      air_valve_enabled: cfg.airValveEnabled,
      air_valve_set_fh_m: -1.5,
      relief_valve_enabled: cfg.reliefValveEnabled,
      compare_protection: !!(cfg.compareProtection && hasProt),
      max_series_points: 400
    };
    if (cfg.ratedPressureM !== null && Number.isFinite(cfg.ratedPressureM) && cfg.ratedPressureM > 0) {
      payload.rated_pressure_m = cfg.ratedPressureM;
    }
    if (cfg.reliefValveEnabled && cfg.reliefSetFhM !== null && Number.isFinite(cfg.reliefSetFhM) && cfg.reliefSetFhM > 0) {
      payload.relief_set_fh_m = cfg.reliefSetFhM;
    }
    return payload;
  }

  function readBatchCloseTimeInput() {
    var inp = $("wh-batch-ts-input");
    var raw = inp ? parseFloat(inp.value) : state.whBatchCloseTimeS;
    if (!Number.isFinite(raw)) raw = 3.0;
    raw = Math.max(0.5, Math.min(120, Math.round(raw * 10) / 10));
    state.whBatchCloseTimeS = raw;
    if (inp) inp.value = String(raw);
    return raw;
  }

  function buildWhMinTimePayload(includeSegment) {
    var cfg = state.whMocCfg;
    var payload = {
      scenario: buildScenarioPayload(),
      mode: state.mode,
      wh_params: state.whParams,
      stage1_time_ratio: cfg.stage1TimeRatio,
      stage1_tau: cfg.stage1Tau,
      air_valve_enabled: cfg.airValveEnabled,
      air_valve_set_fh_m: -1.5,
      relief_valve_enabled: cfg.reliefValveEnabled
    };
    if (includeSegment) {
      payload.up_valve_idx = state.whUpValveIdx;
      payload.down_valve_idx = state.whDownValveIdx;
    }
    if (cfg.ratedPressureM !== null && Number.isFinite(cfg.ratedPressureM) && cfg.ratedPressureM > 0) {
      payload.rated_pressure_m = cfg.ratedPressureM;
    }
    if (cfg.reliefValveEnabled && cfg.reliefSetFhM !== null && Number.isFinite(cfg.reliefSetFhM) && cfg.reliefSetFhM > 0) {
      payload.relief_set_fh_m = cfg.reliefSetFhM;
    }
    return payload;
  }

  function pickFiniteNumber() {
    for (var i = 0; i < arguments.length; i++) {
      var v = arguments[i];
      if (v !== null && v !== undefined && v !== "" && typeof v !== "boolean") {
        var n = Number(v);
        if (Number.isFinite(n)) return n;
      }
    }
    return null;
  }

  function formatRatedPressureSource(comp) {
    if (!comp) return "";
    var src = String(comp.rated_pressure_source || "").trim();
    var pVal = pickFiniteNumber(comp.rated_pressure_m);
    var pTxt = pVal !== null ? (pVal.toFixed(1) + " m") : "";
    if (!src) {
      return "基准：各断面自身稳态工作压力（重力/阀间模式）";
    }
    if (/[\u4e00-\u9fa5]/.test(src)) {
      var prefix = src.indexOf("基准") === 0 ? src : ("基准：" + src);
      if (src.indexOf("用户指定") !== -1 && pTxt && src.indexOf("m") === -1) {
        return prefix + " " + pTxt;
      }
      return prefix;
    }
    var low = src.toLowerCase();
    if (low === "user_specified" || low === "pump_rated_pressure" || low === "user") {
      return "基准：用户指定水泵额定压力 " + (pTxt || "--");
    }
    if (
      low === "local_steady_fh" ||
      low === "per_node_steady_fh" ||
      low === "section_steady_pressure" ||
      low === "node_steady_fh" ||
      low === "gravity_local_steady" ||
      low === "per_section_steady"
    ) {
      return "基准：各断面自身稳态工作压力（重力/阀间模式）";
    }
    if (low === "steady_fh_up_m") {
      return "基准：上游阀门井稳态工作压力 " + (pTxt || "--") + "（重力/阀间模式）";
    }
    if (low === "fallback_down_fh") {
      return "基准：下游阀门井稳态工作压力 " + (pTxt || "--") + "（自动兜底）";
    }
    return "基准：" + src + (pTxt ? (" (" + pTxt + ")") : "");
  }

  function normalizeModeMinTime(obj, flatMinS, flatSolvable, flatRecS, flatReason, trS) {
    var src = (obj && typeof obj === "object") ? obj : {};
    var minS = pickFiniteNumber(
      src.min_close_time_s,
      src.min_time_s,
      src.ts_min_s,
      src.close_time_s,
      flatMinS
    );
    var solvable;
    if (typeof src.solvable === "boolean") solvable = src.solvable;
    else if (typeof src.feasible === "boolean") solvable = src.feasible;
    else if (typeof src.found === "boolean") solvable = src.found;
    else if (typeof src.passed === "boolean") solvable = src.passed;
    else if (typeof flatSolvable === "boolean") solvable = flatSolvable;
    else solvable = (minS !== null);

    if (!solvable) minS = null;

    var recS = pickFiniteNumber(
      src.recommended_close_time_s,
      src.recommended_time_s,
      src.avoid_direct_time_s,
      src.indirect_recommended_s,
      flatRecS
    );
    var fastPass = false;
    if (solvable) {
      if (src.fast_pass === true || src.pass_at_min === true || src.already_pass === true) {
        fastPass = true;
      } else if (minS !== null && minS <= 0.501) {
        fastPass = true;
      }
    }
    if (recS === null && trS !== null && trS > 0.5) {
      recS = Math.ceil((trS * 1.15 + 0.05) * 10) / 10;
    }
    var reasonZh = String(
      src.reason_zh || src.unsolvable_reason || src.status_zh || src.message_zh || flatReason || ""
    ).trim();

    return {
      solvable: !!solvable,
      min_s: minS,
      rec_s: recS,
      fast_pass: fastPass,
      reason_zh: reasonZh,
      max_fh_m: pickFiniteNumber(src.max_fh_m),
      min_fh_m: pickFiniteNumber(src.min_fh_m)
    };
  }

  function normalizeSegMinTimeRes(raw, fallbackSeg) {
    var res = (raw && (raw.result || raw.min_close_time || raw.min_time)) || raw || {};
    var seg = res.segment || fallbackSeg || {};
    var trS = pickFiniteNumber(
      res.phase_time_tr_s,
      res.tr_s,
      seg.phase_time_tr_s,
      fallbackSeg && fallbackSeg.phase_time_tr_s
    );
    var modes = res.modes || {};
    var linObj = res.linear || modes.linear || null;
    var tsObj = res.two_stage || modes.two_stage || null;
    var sharedReason = res.unsolvable_reason || res.reason_zh || "";

    var linear = normalizeModeMinTime(
      linObj,
      pickFiniteNumber(res.linear_min_close_time_s, res.min_close_time_linear_s, res.linear_min_s, res.min_close_time_s),
      typeof res.linear_solvable === "boolean" ? res.linear_solvable : res.solvable,
      pickFiniteNumber(res.recommended_avoid_direct_s, res.recommended_indirect_time_s, res.linear_recommended_s),
      res.linear_reason_zh || sharedReason,
      trS
    );
    var twoStage = normalizeModeMinTime(
      tsObj,
      pickFiniteNumber(res.two_stage_min_close_time_s, res.min_close_time_two_stage_s, res.two_stage_min_s),
      typeof res.two_stage_solvable === "boolean" ? res.two_stage_solvable : res.solvable,
      pickFiniteNumber(res.two_stage_recommended_s, res.recommended_avoid_direct_s),
      res.two_stage_reason_zh || sharedReason,
      trS
    );

    return {
      up_valve_idx: seg.up_valve_idx !== undefined ? seg.up_valve_idx : state.whUpValveIdx,
      down_valve_idx: seg.down_valve_idx !== undefined ? seg.down_valve_idx : state.whDownValveIdx,
      up_valve_number: seg.up_valve_number || (fallbackSeg && fallbackSeg.up_valve_number) || "",
      down_valve_number: seg.down_valve_number || (fallbackSeg && fallbackSeg.down_valve_number) || "",
      phase_time_tr_s: trS,
      linear: linear,
      two_stage: twoStage,
      summary_zh: String(res.summary_zh || "").trim(),
      elapsed_ms: pickFiniteNumber(res.elapsed_ms)
    };
  }

  function normalizeNetControlSeg(ctrlObj, fallbackSegs) {
    if (!ctrlObj) return null;
    if (typeof ctrlObj === "string") {
      return { label: ctrlObj, up_valve_idx: null, down_valve_idx: null, min_s: null };
    }
    var upIdx = pickFiniteNumber(ctrlObj.up_valve_idx);
    var dnIdx = pickFiniteNumber(ctrlObj.down_valve_idx);
    var upNum = String(ctrlObj.up_valve_number || "").trim();
    var dnNum = String(ctrlObj.down_valve_number || "").trim();
    var label = String(ctrlObj.label || ctrlObj.seg_name || ctrlObj.name || "").trim();
    if (!label && upNum && dnNum) label = upNum + "→" + dnNum;
    if (!label && ctrlObj.seg_id) label = String(ctrlObj.seg_id);
    if ((upIdx === null || dnIdx === null) && label && Array.isArray(fallbackSegs)) {
      for (var i = 0; i < fallbackSegs.length; i++) {
        var s = fallbackSegs[i];
        var sLab = (s.up_valve_number || "") + "→" + (s.down_valve_number || "");
        if (sLab === label || String(s.seg_id || "") === label) {
          upIdx = s.up_valve_idx;
          dnIdx = s.down_valve_idx;
          break;
        }
      }
    }
    return {
      label: label || "--",
      up_valve_idx: upIdx,
      down_valve_idx: dnIdx,
      min_s: pickFiniteNumber(
        ctrlObj.linear_min_close_time_s,
        ctrlObj.min_close_time_s,
        ctrlObj.min_time_s,
        ctrlObj.two_stage_min_close_time_s
      )
    };
  }

  function normalizeNetworkMinTimeRes(raw) {
    var res = (raw && (raw.result || raw.network_min_close_time || raw.network_min_time)) || raw || {};
    var sm = res.summary || res;
    var segs = Array.isArray(res.segments)
      ? res.segments
      : (Array.isArray(res.per_segment) ? res.per_segment : (Array.isArray(res.segment_results) ? res.segment_results : []));

    var linMin = pickFiniteNumber(
      res.network_min_linear_s,
      sm.network_min_linear_s,
      sm.network_min_close_time_linear_s,
      sm.unified_min_close_time_linear_s,
      sm.linear_min_close_time_s,
      sm.min_close_time_linear_s,
      sm.linear_unified_min_s,
      res.linear && res.linear.min_close_time_s,
      res.network_min_close_time_linear_s,
      res.linear_min_close_time_s
    );
    var tsMin = pickFiniteNumber(
      res.network_min_two_stage_s,
      sm.network_min_two_stage_s,
      sm.network_min_close_time_two_stage_s,
      sm.unified_min_close_time_two_stage_s,
      sm.two_stage_min_close_time_s,
      sm.min_close_time_two_stage_s,
      sm.two_stage_unified_min_s,
      res.two_stage && res.two_stage.min_close_time_s,
      res.network_min_close_time_two_stage_s,
      res.two_stage_min_close_time_s
    );
    var recOps = pickFiniteNumber(
      res.recommended_uniform_time_s,
      sm.recommended_uniform_time_s,
      sm.recommended_unified_close_time_s,
      sm.recommended_ops_close_time_s,
      sm.recommended_close_time_s,
      sm.recommended_time_s,
      sm.ops_recommended_s,
      res.recommended_unified_close_time_s,
      res.recommended_ops_close_time_s,
      res.recommended_close_time_s
    );

    // 若后端未单独给推荐运维时间，则取线性/两阶段最短时间中较大者乘以 1.2 安全裕度并向上取 0.5s
    if (recOps === null) {
      var baseT = linMin !== null ? linMin : tsMin;
      if (baseT !== null) {
        recOps = Math.max(3.0, Math.ceil(baseT * 1.2 * 2) / 2);
      }
    }

    var ctrlRaw =
      res.governing_linear_segment ||
      sm.governing_linear_segment ||
      res.governing_two_stage_segment ||
      sm.controlling_segment ||
      sm.linear_controlling_segment ||
      sm.bottleneck_segment ||
      sm.critical_segment ||
      res.controlling_segment ||
      res.linear_controlling_segment ||
      null;
    if (!ctrlRaw && (sm.controlling_up_valve_idx !== undefined || sm.controlling_segment_label)) {
      ctrlRaw = {
        up_valve_idx: sm.controlling_up_valve_idx,
        down_valve_idx: sm.controlling_down_valve_idx,
        label: sm.controlling_segment_label || sm.controlling_segment_name
      };
    }
    var ctrlSeg = normalizeNetControlSeg(ctrlRaw, segs);

    var unsList = [];
    var rawUns = Array.isArray(res.unsolvable_segments)
      ? res.unsolvable_segments
      : (Array.isArray(sm.unsolvable_segments) ? sm.unsolvable_segments : []);
    if (rawUns.length) {
      unsList = rawUns.map(function (u) {
        if (typeof u === "string") {
          return { label: u, up_valve_idx: null, down_valve_idx: null, reason_zh: "需增设减压阀/泄压阀或升压级" };
        }
        var lab = String(u.label || ((u.up_valve_number && u.down_valve_number) ? (u.up_valve_number + "→" + u.down_valve_number) : (u.seg_id || "--")));
        return {
          label: lab,
          up_valve_idx: pickFiniteNumber(u.up_valve_idx),
          down_valve_idx: pickFiniteNumber(u.down_valve_idx),
          reason_zh: String(u.reason_zh || u.unsolvable_reason || u.message_zh || "需增设减压阀/泄压阀或升压级").trim()
        };
      });
    }

    // 整理逐段反算映射表，供排查表格行内回显
    var map = Object.create(null);
    var derivedCtrl = null;
    for (var i = 0; i < segs.length; i++) {
      var row = segs[i];
      if (!row) continue;
      var lObj = (row.linear && typeof row.linear === "object") ? row.linear : {};
      var tObj = (row.two_stage && typeof row.two_stage === "object") ? row.two_stage : {};
      var lMin = pickFiniteNumber(
        row.linear_min_time_s,
        row.linear_min_close_time_s,
        row.min_close_time_linear_s,
        lObj.min_time_s,
        lObj.min_close_time_s,
        row.min_close_time_s
      );
      var tMin = pickFiniteNumber(
        row.two_stage_min_time_s,
        row.two_stage_min_close_time_s,
        row.min_close_time_two_stage_s,
        tObj.min_time_s,
        tObj.min_close_time_s
      );
      var lStatusStr = String(row.linear_status || lObj.status || "").toLowerCase();
      var tStatusStr = String(row.two_stage_status || tObj.status || "").toLowerCase();
      var lSolv = typeof row.linear_solvable === "boolean"
        ? row.linear_solvable
        : (lStatusStr ? (lStatusStr !== "unsolvable_by_time" && lStatusStr !== "unsolvable")
          : (typeof lObj.solvable === "boolean" ? lObj.solvable : (typeof row.solvable === "boolean" ? row.solvable : (lMin !== null))));
      var tSolv = typeof row.two_stage_solvable === "boolean"
        ? row.two_stage_solvable
        : (tStatusStr ? (tStatusStr !== "unsolvable_by_time" && tStatusStr !== "unsolvable")
          : (typeof tObj.solvable === "boolean" ? tObj.solvable : (typeof row.solvable === "boolean" ? row.solvable : (tMin !== null))));
      if (!lSolv) lMin = null;
      if (!tSolv) tMin = null;
      var statusStr = String(row.status || "").toLowerCase();
      var anySolv = lSolv || tSolv;
      if (statusStr === "unsolvable" || statusStr === "unsolvable_by_time") anySolv = false;
      var fastPass = anySolv && (
        statusStr === "fast_pass" ||
        statusStr === "already_pass_at_fast" ||
        lStatusStr === "already_pass_at_fast" ||
        row.fast_pass === true ||
        (lSolv && lMin !== null && lMin <= 0.501) ||
        (!lSolv && tSolv && tMin !== null && tMin <= 0.501)
      );
      var reason = String(row.reason_zh || row.unsolvable_reason || lObj.reason_zh || tObj.reason_zh || "").trim();
      var entry = {
        up_valve_idx: pickFiniteNumber(row.up_valve_idx),
        down_valve_idx: pickFiniteNumber(row.down_valve_idx),
        up_valve_number: String(row.up_valve_number || ""),
        down_valve_number: String(row.down_valve_number || ""),
        linear_solvable: lSolv,
        two_stage_solvable: tSolv,
        linear_min_s: lMin,
        two_stage_min_s: tMin,
        any_solvable: anySolv,
        fast_pass: fastPass,
        reason_zh: reason,
        badge_zh: String(row.badge_zh || "").trim()
      };
      if (entry.up_valve_idx !== null && entry.down_valve_idx !== null) {
        map[entry.up_valve_idx + "_" + entry.down_valve_idx] = entry;
      }
      if (entry.up_valve_number && entry.down_valve_number) {
        map[entry.up_valve_number + "->" + entry.down_valve_number] = entry;
      }
      if (!anySolv && !rawUns.length) {
        unsList.push({
          label: (entry.up_valve_number && entry.down_valve_number) ? (entry.up_valve_number + "→" + entry.down_valve_number) : String(row.seg_id || "--"),
          up_valve_idx: entry.up_valve_idx,
          down_valve_idx: entry.down_valve_idx,
          reason_zh: reason || "稳态超压，需增设减压阀/泄压阀或升压级"
        });
      }
      if (lSolv && lMin !== null && (!derivedCtrl || lMin > derivedCtrl.min_s)) {
        derivedCtrl = {
          label: (entry.up_valve_number && entry.down_valve_number) ? (entry.up_valve_number + "→" + entry.down_valve_number) : String(row.seg_id || "--"),
          up_valve_idx: entry.up_valve_idx,
          down_valve_idx: entry.down_valve_idx,
          min_s: lMin
        };
      }
    }

    if (!ctrlSeg && derivedCtrl) ctrlSeg = derivedCtrl;
    var unsolvableCnt = pickFiniteNumber(sm.unsolvable_count, res.unsolvable_count);
    if (unsolvableCnt === null) unsolvableCnt = unsList.length;

    return {
      linear_min_s: linMin,
      two_stage_min_s: tsMin,
      recommended_ops_s: recOps,
      controlling_segment: ctrlSeg,
      unsolvable_count: unsolvableCnt,
      unsolvable_segments: unsList,
      total_segments: pickFiniteNumber(sm.total_segments, res.total_segments, segs.length) || 0,
      elapsed_ms: pickFiniteNumber(sm.elapsed_ms, res.elapsed_ms),
      summary_zh: String(sm.summary_zh || res.summary_zh || "").trim(),
      per_segment_map: map
    };
  }

  async function runBatchValveScreening(isAuto, overrideCloseTimeS) {
    var sumEl = $("wh-seg-batch-summary");
    var tblEl = $("wh-seg-table");
    if (!BACKEND_AVAILABLE) {
      if (sumEl) sumEl.textContent = OFFLINE_MOC_MSG + "（离线模式仍可查看上方阀间段拓扑、相长 Tr 与下方茹科夫斯基初筛）";
      if (!isAuto) showToast(OFFLINE_MOC_MSG, "warn");
      return;
    }
    if (state.whBatchLoading) return;
    var batchTs = (overrideCloseTimeS !== undefined && Number.isFinite(overrideCloseTimeS))
      ? Math.max(0.5, Math.min(120, Math.round(overrideCloseTimeS * 10) / 10))
      : readBatchCloseTimeInput();
    state.whBatchCloseTimeS = batchTs;
    if ($("wh-batch-ts-input")) $("wh-batch-ts-input").value = String(batchTs);

    state.whBatchLoading = true;
    var btn = $("btn-wh-screen-all");
    var btnRun = $("btn-wh-batch-run");
    if (btn) { btn.disabled = true; btn.textContent = "排查计算中..."; }
    if (btnRun) { btnRun.disabled = true; btnRun.textContent = "批量重算中..."; }
    if (sumEl) sumEl.textContent = "正在按全网统一关阀时间 Ts=" + batchTs.toFixed(1) + "s 批量执行 1D MOC 瞬态排查...";

    try {
      var payload = buildWhSimPayload();
      payload.close_time_s = batchTs;
      payload.action_time_s = batchTs;
      var resp = await fetch("/api/water-hammer/segments", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload)
      });
      var rawText = await resp.text();
      var data = null;
      try { data = JSON.parse(rawText); } catch (_e) { data = null; }
      if (!resp.ok || !data || data.ok === false) {
        throw new Error((data && (data.error || data.detail)) || ("HTTP " + resp.status));
      }
      var screening = data.screening || data;
      state.whBatchScreening = screening;
      state.whBatchLoadedOnce = true;
      renderWhBatchTable();
      if (!isAuto) {
        var sm = screening.summary || {};
        showToast(
          "全网阀间排查完成 (Ts=" + batchTs.toFixed(1) + "s)：共 " + (sm.total_segments || 0) + " 段（不满足 " + (sm.fail_count || 0) + " / 预警 " + (sm.warn_count || 0) + "）",
          (sm.fail_count || 0) > 0 ? "warn" : "success"
        );
      }
    } catch (err) {
      if (sumEl) sumEl.textContent = "全网阀间排查失败：" + err.message;
      if (tblEl && !state.whBatchScreening) tblEl.innerHTML = "";
      if (!isAuto) showToast("阀间排查失败：" + err.message, "error");
    } finally {
      state.whBatchLoading = false;
      if (btn) { btn.disabled = false; btn.textContent = "全网阀间排查"; }
      if (btnRun) { btnRun.disabled = false; btnRun.textContent = "按此时间批量重算"; }
    }
  }

  async function runNetworkMinCloseTime() {
    var box = $("wh-net-mintime-box");
    if (!BACKEND_AVAILABLE) {
      showToast("离线模式暂不支持全网最短关闭时间反算，请在本地工作台模式下使用", "warn");
      if (box) {
        box.innerHTML = '<div class="muted-text">离线模式暂不支持全网最短关闭时间反算，请在本地工作台模式下运行。</div>';
        box.classList.remove("hidden");
      }
      return null;
    }
    if (state.whNetMinTimeLoading) return null;
    state.whNetMinTimeLoading = true;
    var btn = $("btn-wh-net-mintime");
    if (btn) { btn.disabled = true; btn.textContent = "全网反算中..."; }
    if (box) {
      box.innerHTML = '<div class="muted-text">正在对全网全部阀间段执行线性与两阶段缓闭最短安全关闭时间反算，请稍候...</div>';
      box.classList.remove("hidden");
    }

    try {
      var payload = buildWhMinTimePayload(false);
      var resp = await fetch("/api/water-hammer/network-min-close-time", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload)
      });
      var rawText = await resp.text();
      var data = null;
      try { data = JSON.parse(rawText); } catch (_e) { data = null; }
      if (!resp.ok || !data || data.ok === false) {
        throw new Error((data && (data.error || data.detail)) || ("HTTP " + resp.status));
      }
      var norm = normalizeNetworkMinTimeRes(data);
      state.whNetMinTimeRes = norm;
      state.whNetMinTimeMap = norm.per_segment_map || Object.create(null);
      renderWhNetMinTimeBox();
      if (state.whBatchScreening) renderWhBatchTable();

      var recTxt = norm.recommended_ops_s !== null ? ("推荐运维统一关阀 ≥ " + norm.recommended_ops_s.toFixed(1) + "s") : "反算完成";
      showToast(
        "全网最短关闭时间反算完成：" + recTxt + (norm.unsolvable_count > 0 ? ("（另有 " + norm.unsolvable_count + " 段需增设防护）") : ""),
        norm.unsolvable_count > 0 ? "warn" : "success"
      );
      return norm;
    } catch (err) {
      if (box) {
        box.innerHTML = '<div class="val-neg">全网最短关闭时间反算失败：' + escHtml(err.message) + '</div>';
        box.classList.remove("hidden");
      }
      showToast("全网反算失败：" + err.message, "error");
      return null;
    } finally {
      state.whNetMinTimeLoading = false;
      if (btn) { btn.disabled = false; btn.textContent = "反算全网最短关闭时间"; }
    }
  }

  function renderWhNetMinTimeBox() {
    var box = $("wh-net-mintime-box");
    var res = state.whNetMinTimeRes;
    if (!box) return;
    if (!res) {
      box.innerHTML = "";
      box.classList.add("hidden");
      return;
    }

    var linStr = res.linear_min_s !== null ? ("≥ " + res.linear_min_s.toFixed(1) + " s") : "需加防护";
    var tsStr = res.two_stage_min_s !== null ? ("≥ " + res.two_stage_min_s.toFixed(1) + " s") : "需加防护";
    var recS = res.recommended_ops_s;
    var recStr = recS !== null ? ("≥ " + recS.toFixed(1) + " s") : "--";

    var html =
      '<div class="wh-net-mt-head">全网统一最短关闭时间：线性 <strong>' + escHtml(linStr) + '</strong> ｜ 两阶段缓闭 <strong>' + escHtml(tsStr) + '</strong></div>';

    html += '<div class="wh-net-mt-rec">' +
      '<span>推荐运维统一关阀时间 <span class="wh-net-mt-rec-val">' + escHtml(recStr) + '</span></span>' +
      (recS !== null
        ? '<button type="button" class="btn btn-primary btn-sm js-wh-apply-net-ts" data-ts="' + recS.toFixed(1) + '">一键设为全网统一时间</button>'
        : '') +
      '</div>';

    if (res.controlling_segment && res.controlling_segment.label) {
      var cs = res.controlling_segment;
      var canJump = cs.up_valve_idx !== null && cs.down_valve_idx !== null;
      var ctrlInner = canJump
        ? '<button type="button" class="wh-seg-jump-link js-wh-jump-seg" data-up="' + cs.up_valve_idx + '" data-dn="' + cs.down_valve_idx + '" title="点击直接定位该控制段并运行 MOC">' + escHtml(cs.label) + '</button>'
        : '<strong>' + escHtml(cs.label) + '</strong>';
      var msTxt = res.elapsed_ms !== null ? (' <span class="muted-text">(' + res.elapsed_ms.toFixed(0) + 'ms)</span>') : '';
      html += '<div class="wh-net-mt-ctrl">全网控制段：' + ctrlInner + (cs.min_s !== null ? ('（线性需 ≥ ' + cs.min_s.toFixed(1) + 's）') : '') + msTxt + '</div>';
    }

    if (res.unsolvable_count > 0) {
      html += '<div class="wh-net-mt-unsolvable">' +
        '<div class="wh-net-mt-unsolvable-title">⚠ 另有 ' + res.unsolvable_count + ' 个阀间段仅调关阀时间无法满足（稳态超压，需增设减压阀/泄压阀或升压级）：</div>';
      var list = res.unsolvable_segments || [];
      if (list.length) {
        html += list.map(function (u) {
          var segEl = (u.up_valve_idx !== null && u.down_valve_idx !== null)
            ? '<button type="button" class="wh-seg-jump-link js-wh-jump-seg" data-up="' + u.up_valve_idx + '" data-dn="' + u.down_valve_idx + '">' + escHtml(u.label) + '</button>'
            : '<strong>' + escHtml(u.label) + '</strong>';
          var rsn = u.reason_zh || "需增设减压阀/泄压阀或升压级";
          return '<div class="wh-net-mt-unsolvable-item">• ' + segEl + '：' + escHtml(rsn) + '</div>';
        }).join("");
      } else {
        html += '<div class="wh-net-mt-unsolvable-item">• 存在稳态超压控制段，需增设减压阀/泄压阀或升压级</div>';
      }
      html += '</div>';
    }

    box.innerHTML = html;
    box.classList.remove("hidden");

    var applyBtn = box.querySelector(".js-wh-apply-net-ts");
    if (applyBtn) {
      applyBtn.addEventListener("click", function () {
        var targetTs = parseFloat(applyBtn.dataset.ts);
        if (!Number.isFinite(targetTs)) return;
        targetTs = Math.max(0.5, Math.min(120, Math.round(targetTs * 10) / 10));
        state.whBatchCloseTimeS = targetTs;
        if ($("wh-batch-ts-input")) $("wh-batch-ts-input").value = String(targetTs);
        runBatchValveScreening(false, targetTs);
      });
    }
    box.querySelectorAll(".js-wh-jump-seg").forEach(function (jBtn) {
      jBtn.addEventListener("click", function () {
        var upIdx = parseInt(jBtn.dataset.up, 10);
        var dnIdx = parseInt(jBtn.dataset.dn, 10);
        if (Number.isFinite(upIdx) && Number.isFinite(dnIdx)) {
          selectValveSegmentAndRun(upIdx, dnIdx, { focus3d: true, runMoc: true });
        }
      });
    });
  }

  function applyMinCloseTimeAndRun(closureMode, targetTs) {
    var ts = parseFloat(targetTs);
    if (!Number.isFinite(ts) || ts < 0.1) ts = 0.5;
    ts = Math.max(0.1, Math.min(120, Math.round(ts * 10) / 10));

    // 1) 切回关阀模式并同步分段按钮
    state.whMocCfg.operation = "close";
    document.querySelectorAll("#wh-op-group .seg-btn").forEach(function (b) {
      b.classList.toggle("active", b.dataset.op === "close");
    });

    // 2) 切换对应关闭规律并同步两阶段参数区显隐
    var cm = closureMode === "two_stage" ? "two_stage" : "linear";
    state.whMocCfg.closureMode = cm;
    document.querySelectorAll("#wh-closure-group .seg-btn").forEach(function (b) {
      b.classList.toggle("active", b.dataset.cm === cm);
    });
    var tsWrap = $("wh-two-stage-wrap");
    if (tsWrap) tsWrap.classList.toggle("hidden", cm !== "two_stage");

    // 3) 回填 Ts 输入框与滑块并更新水锤类型标签
    state.whMocCfg.actionTimeS = ts;
    if ($("wh-action-time")) $("wh-action-time").value = String(ts);
    if ($("wh-action-time-slider")) $("wh-action-time-slider").value = String(Math.max(0.5, Math.min(60, ts)));
    updateHammerTypeBadge();

    // 4) 立即运行单段 MOC 仿真刷新规范清单与底部双图
    runValveWaterHammerMoc({ switchToCharts: false });
  }

  async function runSegmentMinCloseTime() {
    var box = $("wh-seg-mintime-box");
    if (!BACKEND_AVAILABLE) {
      showToast("离线模式暂不支持本段最短关闭时间反算，请在本地工作台模式下使用", "warn");
      if (box) {
        box.innerHTML = '<div class="muted-text">离线模式暂不支持本段最短关闭时间反算，请在本地工作台模式下运行。</div>';
        box.classList.remove("hidden");
      }
      return null;
    }
    if (state.whUpValveIdx === null || state.whDownValveIdx === null || !state.whActiveSeg) {
      showToast("请先选择有效的“上游阀门井 → 下游操作阀门井”计算段", "warn");
      return null;
    }
    if (state.whSegMinTimeLoading) return null;

    state.whSegMinTimeLoading = true;
    var btn = $("btn-wh-seg-mintime");
    if (btn) { btn.disabled = true; btn.textContent = "反算中..."; }
    if (box) {
      box.innerHTML = '<div class="muted-text">正在基于 1D MOC 二分反算本段最短安全关闭时间（线性 vs 两阶段缓闭）...</div>';
      box.classList.remove("hidden");
    }

    try {
      var payload = buildWhMinTimePayload(true);
      var resp = await fetch("/api/water-hammer/min-close-time", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload)
      });
      var rawText = await resp.text();
      var data = null;
      try { data = JSON.parse(rawText); } catch (_e) { data = null; }
      if (!resp.ok || !data || data.ok === false) {
        throw new Error((data && (data.error || data.detail)) || ("HTTP " + resp.status));
      }
      var norm = normalizeSegMinTimeRes(data, state.whActiveSeg);
      state.whSegMinTimeRes = norm;
      renderWhSegMinTimeBox();
      showToast("本段最短安全关闭时间反算完成", "success");
      return norm;
    } catch (err) {
      if (box) {
        box.innerHTML = '<div class="val-neg">本段最短时间反算失败：' + escHtml(err.message) + '</div>';
        box.classList.remove("hidden");
      }
      showToast("反算本段最短时间失败：" + err.message, "error");
      return null;
    } finally {
      state.whSegMinTimeLoading = false;
      if (btn) { btn.disabled = false; btn.textContent = "反算本段最短时间"; }
    }
  }

  function renderWhSegMinTimeBox() {
    var box = $("wh-seg-mintime-box");
    var res = state.whSegMinTimeRes;
    if (!box) return;
    if (!res) {
      box.innerHTML = "";
      box.classList.add("hidden");
      return;
    }

    var trS = res.phase_time_tr_s;
    var trTxt = trS !== null ? ("Tr=" + trS.toFixed(2) + "s") : "";
    var lin = res.linear;
    var ts = res.two_stage;

    function formatModeLine(m) {
      if (!m.solvable || m.min_s === null) {
        return {
          cls: "is-fail",
          val: "调时间无法满足",
          sub: m.reason_zh || "稳态超压或严重负压，需增设减压阀/泄压阀/空气阀或提高管材 PN"
        };
      }
      if (m.fast_pass) {
        var recTxt = (trS !== null && trS > 0.5 && m.rec_s !== null)
          ? ("0.5s 快速可过，建议 ≥ " + m.rec_s.toFixed(1) + "s 避开直接水锤")
          : "0.5s 快速可过（已避开直接水锤）";
        return {
          cls: "is-ok",
          val: recTxt,
          sub: m.reason_zh || "当前工况下短历时关闭即可满足规范底线"
        };
      }
      return {
        cls: "",
        val: "不得低于 " + m.min_s.toFixed(1) + " s",
        sub: m.reason_zh || ((m.max_fh_m !== null && m.min_fh_m !== null)
          ? ("临界水头：最高 " + m.max_fh_m.toFixed(1) + "m / 最低 " + m.min_fh_m.toFixed(1) + "m")
          : "满足 GB/T 50265-2022 全部红线的最短关阀历时")
      };
    }

    var linInfo = formatModeLine(lin);
    var tsInfo = formatModeLine(ts);

    var linDisabled = (!lin.solvable || lin.min_s === null) ? ' disabled title="' + escHtml(linInfo.sub) + '"' : '';
    var tsDisabled = (!ts.solvable || ts.min_s === null) ? ' disabled title="' + escHtml(tsInfo.sub) + '"' : '';

    box.innerHTML =
      '<div class="wh-seg-mt-head">' +
        '<span>本段最短安全关闭时间反算</span>' +
        (trTxt ? '<span class="mini-tag tag-info">' + escHtml(trTxt) + '</span>' : '') +
      '</div>' +
      '<div class="wh-seg-mt-rows">' +
        '<div class="wh-seg-mt-row">' +
          '<div class="wh-seg-mt-row-top">' +
            '<span class="wh-seg-mt-mode">单阶段线性关闭</span>' +
            '<span class="wh-seg-mt-val ' + linInfo.cls + '">' + escHtml(linInfo.val) + '</span>' +
          '</div>' +
          '<div class="wh-seg-mt-sub">' + escHtml(linInfo.sub) + '</div>' +
        '</div>' +
        '<div class="wh-seg-mt-row">' +
          '<div class="wh-seg-mt-row-top">' +
            '<span class="wh-seg-mt-mode">两阶段缓闭（10.4.4条）</span>' +
            '<span class="wh-seg-mt-val ' + tsInfo.cls + '">' + escHtml(tsInfo.val) + '</span>' +
          '</div>' +
          '<div class="wh-seg-mt-sub">' + escHtml(tsInfo.sub) + '</div>' +
        '</div>' +
      '</div>' +
      '<div class="wh-seg-mt-actions">' +
        '<button type="button" class="btn btn-primary btn-sm js-wh-apply-seg-linear" data-ts="' + (lin.min_s !== null ? lin.min_s.toFixed(1) : "") + '"' + linDisabled + '>应用线性最短时间</button>' +
        '<button type="button" class="btn btn-accent btn-sm js-wh-apply-seg-twostage" data-ts="' + (ts.min_s !== null ? ts.min_s.toFixed(1) : "") + '"' + tsDisabled + '>应用两阶段最短时间</button>' +
      '</div>';

    box.classList.remove("hidden");

    var btnLin = box.querySelector(".js-wh-apply-seg-linear");
    if (btnLin && !btnLin.disabled) {
      btnLin.addEventListener("click", function () {
        applyMinCloseTimeAndRun("linear", parseFloat(btnLin.dataset.ts));
      });
    }
    var btnTs = box.querySelector(".js-wh-apply-seg-twostage");
    if (btnTs && !btnTs.disabled) {
      btnTs.addEventListener("click", function () {
        applyMinCloseTimeAndRun("two_stage", parseFloat(btnTs.dataset.ts));
      });
    }
  }

  function renderWhBatchTable() {
    var scr = state.whBatchScreening;
    var tblEl = $("wh-seg-table");
    var sumEl = $("wh-seg-batch-summary");
    if (!tblEl) return;
    if (!scr || !Array.isArray(scr.segments)) {
      tblEl.innerHTML = "";
      return;
    }

    var allSegs = scr.segments;
    var sm = scr.summary || {};
    var failCnt = sm.fail_count !== undefined ? sm.fail_count : allSegs.filter(function (r) { return r.risk_level === "不满足规范"; }).length;
    var warnCnt = sm.warn_count !== undefined ? sm.warn_count : allSegs.filter(function (r) { return r.risk_level === "预警(需防护)"; }).length;
    var passCnt = sm.pass_count !== undefined ? sm.pass_count : allSegs.filter(function (r) { return r.risk_level === "满足规范"; }).length;

    if ($("wh-cnt-all")) $("wh-cnt-all").textContent = String(allSegs.length);
    if ($("wh-cnt-fail")) $("wh-cnt-fail").textContent = String(failCnt);
    if ($("wh-cnt-warn")) $("wh-cnt-warn").textContent = String(warnCnt);
    if ($("wh-cnt-pass")) $("wh-cnt-pass").textContent = String(passCnt);

    if (sumEl) {
      var usedTs = (scr.params && Number.isFinite(Number(scr.params.close_time_s)))
        ? Number(scr.params.close_time_s)
        : state.whBatchCloseTimeS;
      sumEl.textContent =
        "统一Ts=" + usedTs.toFixed(1) + "s · 共 " + allSegs.length + " 个相邻阀间段 · 不满足 " + failCnt + " / 预警 " + warnCnt + " / 满足 " + passCnt +
        (sm.direct_hammer_count ? (" · 直接水锤 " + sm.direct_hammer_count + " 段") : "") +
        (sm.elapsed_ms ? (" (" + Number(sm.elapsed_ms).toFixed(0) + "ms)") : "");
    }

    var f = state.whBatchFilter;
    var filtered = allSegs.filter(function (r) {
      if (f === "fail") return r.risk_level === "不满足规范";
      if (f === "warn") return r.risk_level === "预警(需防护)";
      if (f === "pass") return r.risk_level === "满足规范";
      return true;
    });

    if (!filtered.length) {
      tblEl.innerHTML = '<div class="muted-text" style="padding:6px 0;">当前筛选条件下无阀间水锤段</div>';
      return;
    }

    var mtMap = state.whNetMinTimeMap || Object.create(null);
    tblEl.innerHTML =
      '<table class="data-table"><thead><tr><th>阀间段</th><th>类型/Tr</th><th>极值fh(m)</th><th>判定/最短Ts</th></tr></thead><tbody>' +
      filtered.map(function (r) {
        var rCls = r.risk_level === "不满足规范" ? "tag-danger" : (r.risk_level === "预警(需防护)" ? "tag-warn" : "tag-ok");
        var rShort = r.risk_level === "不满足规范" ? "不满足" : (r.risk_level === "预警(需防护)" ? "预警" : "满足");
        var tCls = r.hammer_type === "direct" ? "tag-danger" : (r.hammer_type === "indirect" ? "tag-info" : "tag-open");
        var tTxt = r.hammer_type === "direct" ? "直接" : (r.hammer_type === "indirect" ? "间接" : "开阀");
        var isAct = (r.up_valve_idx === state.whUpValveIdx && r.down_valve_idx === state.whDownValveIdx);

        var mtBadgeHtml = "";
        var mtRec = mtMap[r.up_valve_idx + "_" + r.down_valve_idx] || mtMap[r.up_valve_number + "->" + r.down_valve_number];
        if (mtRec) {
          var mtCls = "mt-warn";
          var mtTxt = "";
          var mtTip = "";
          if (!mtRec.any_solvable) {
            mtCls = "mt-fail";
            mtTxt = mtRec.badge_zh || "需加防护";
            mtTip = mtRec.reason_zh || "调时间无法满足，需增设减压阀/泄压阀或升压级";
          } else if (mtRec.fast_pass) {
            mtCls = "mt-ok";
            mtTxt = mtRec.badge_zh || "快速可过";
            mtTip = "线性/缓闭 0.5s 即可满足规范红线";
          } else {
            var showMin = (state.whMocCfg.closureMode === "two_stage" && mtRec.two_stage_min_s !== null)
              ? mtRec.two_stage_min_s
              : (mtRec.linear_min_s !== null ? mtRec.linear_min_s : mtRec.two_stage_min_s);
            mtCls = (showMin !== null && showMin <= state.whBatchCloseTimeS + 1e-6) ? "mt-ok" : "mt-warn";
            mtTxt = mtRec.badge_zh || (showMin !== null ? ("最短≥" + showMin.toFixed(1) + "s") : "需加防护");
            mtTip = "线性最短: " + (mtRec.linear_min_s !== null ? (mtRec.linear_min_s.toFixed(1) + "s") : "不可解") +
              " | 两阶段最短: " + (mtRec.two_stage_min_s !== null ? (mtRec.two_stage_min_s.toFixed(1) + "s") : "不可解");
          }
          mtBadgeHtml = '<br><span class="wh-row-mt-tag ' + mtCls + '" title="' + escHtml(mtTip) + '">' + escHtml(mtTxt) + '</span>';
        }

        return '<tr class="clickable' + (isAct ? " wh-seg-active" : "") + '" data-up="' + r.up_valve_idx + '" data-dn="' + r.down_valve_idx + '" title="' + escHtml(r.summary_zh || "") + '">' +
          '<td><strong>' + escHtml(r.up_valve_number) + '→' + escHtml(r.down_valve_number) + '</strong><br><span class="muted-text">' + Number(r.total_length_m).toFixed(0) + 'm · ' + r.pipe_count + '管</span></td>' +
          '<td><span class="mini-tag ' + tCls + '">' + tTxt + '</span><br><span class="muted-text">' + Number(r.phase_time_tr_s).toFixed(2) + 's</span></td>' +
          '<td><span class="val-pos">' + Number(r.max_fh_m).toFixed(1) + '</span><br><span class="val-neg">' + Number(r.min_fh_m).toFixed(1) + '</span></td>' +
          '<td><span class="mini-tag ' + rCls + '">' + rShort + '</span>' + mtBadgeHtml + '</td>' +
          '</tr>';
      }).join("") +
      '</tbody></table>';

    tblEl.querySelectorAll("tr.clickable[data-up]").forEach(function (tr) {
      tr.addEventListener("click", function () {
        var upIdx = Number(tr.dataset.up);
        var dnIdx = Number(tr.dataset.dn);
        selectValveSegmentAndRun(upIdx, dnIdx, { focus3d: true, runMoc: true });
      });
    });
  }

  function selectValveSegmentAndRun(upIdx, downIdx, opts) {
    opts = opts || {};
    state.whUpValveIdx = upIdx;
    state.whDownValveIdx = downIdx;
    state.whSegMinTimeRes = null;
    renderWhSegMinTimeBox();
    var upSel = $("wh-up-valve");
    if (upSel) upSel.value = String(upIdx);
    updateWhDownValveOptions(true);
    if ($("wh-down-valve") && downIdx !== null) $("wh-down-valve").value = String(downIdx);
    state.whActiveSeg = computeLocalValveSegmentMeta(state.whUpValveIdx, state.whDownValveIdx);
    updateWhSegmentMetaUI();
    updateHammerTypeBadge();
    renderWhBatchTable();

    if (opts.focus3d) {
      setWaterHammerFocus3D(true, true);
    } else if (state.whFocus3D) {
      updateAll3DVisuals();
    }

    if (opts.runMoc) {
      runMocSimulation({ switchToCharts: !!opts.switchToCharts });
    }
  }

  function runValveWaterHammerMoc(opts) {
    return runMocSimulation(opts);
  }

  async function runMocSimulation(opts) {
    opts = opts || {};
    if (!BACKEND_AVAILABLE) {
      showToast(OFFLINE_MOC_MSG, "warn");
      if ($("wh-moc-empty-hint")) {
        $("wh-moc-empty-hint").textContent = OFFLINE_MOC_MSG + "。当前离线模式支持阀门井识别、相长 Tr 计算与茹科夫斯基初筛。";
      }
      return null;
    }
    if (state.whUpValveIdx === null || state.whDownValveIdx === null || !state.whActiveSeg) {
      showToast("请先选择有效的“上游阀门井 → 下游操作阀门井”计算段", "warn");
      return null;
    }
    if (state.whMocRunning) return null;

    state.whMocRunning = true;
    var btn = $("btn-wh-run-moc");
    if (btn) { btn.disabled = true; btn.textContent = "MOC 求解中..."; }

    try {
      var payload = buildWhSimPayload();
      var resp = await fetch("/api/water-hammer/simulate", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload)
      });
      var rawText = await resp.text();
      var data = null;
      try { data = JSON.parse(rawText); } catch (_e) { data = null; }
      if (!resp.ok || !data || data.ok === false) {
        throw new Error((data && (data.error || data.detail)) || ("HTTP " + resp.status));
      }
      var sim = data.simulation || data;
      state.whMocRes = sim;

      if ($("bview-wh-dot")) $("bview-wh-dot").classList.remove("hidden");
      renderWhMocResultCard();
      updateAll3DVisuals();
      if (opts.switchToCharts) {
        switchBottomView("wh_moc");
      } else if (state.bottomView === "wh_moc") {
        renderWhCharts();
      } else {
        updateWhChartHeader();
      }

      var risk = (sim.compliance && sim.compliance.risk_level) || "";
      showToast(
        "MOC 计算完成：" + sim.segment.up_valve_number + "→" + sim.segment.down_valve_number + " [" + risk + "]",
        risk === "不满足规范" ? "warn" : "success"
      );
      return sim;
    } catch (err) {
      showToast("MOC 水锤计算失败：" + err.message, "error");
      return null;
    } finally {
      state.whMocRunning = false;
      if (btn) { btn.disabled = false; btn.textContent = "运行 MOC 水锤计算"; }
    }
  }

  function renderWhMocResultCard() {
    var sim = state.whMocRes;
    var vBadge = $("wh-moc-verdict-badge");
    var emptyHint = $("wh-moc-empty-hint");
    var bodyEl = $("wh-moc-result-body");
    var ratedSrcEl = $("wh-moc-rated-source");
    if (!bodyEl || !emptyHint || !vBadge) return;

    if (!sim || !sim.metrics || !sim.compliance) {
      vBadge.className = "mini-tag";
      vBadge.textContent = "待计算";
      emptyHint.classList.remove("hidden");
      bodyEl.classList.add("hidden");
      if (ratedSrcEl) { ratedSrcEl.textContent = ""; ratedSrcEl.classList.add("hidden"); }
      return;
    }

    emptyHint.classList.add("hidden");
    bodyEl.classList.remove("hidden");

    var mt = sim.metrics;
    var comp = sim.compliance;
    if (ratedSrcEl) {
      ratedSrcEl.textContent = formatRatedPressureSource(comp);
      ratedSrcEl.classList.remove("hidden");
    }
    var gi = sim.grid_info || {};
    var risk = comp.risk_level || "满足规范";
    var vCls = risk === "不满足规范" ? "tag-danger" : (risk === "预警(需防护)" ? "tag-warn" : "tag-ok");
    vBadge.className = "mini-tag " + vCls;
    vBadge.textContent = risk;

    var tBadge = $("wh-moc-type-badge");
    if (tBadge) {
      var tCls = mt.hammer_type === "direct" ? "tag-danger" : (mt.hammer_type === "indirect" ? "tag-info" : "tag-open");
      tBadge.className = "mini-tag " + tCls;
      tBadge.textContent = mt.hammer_type_zh || mt.hammer_type;
    }
    if ($("wh-moc-elapsed")) {
      $("wh-moc-elapsed").textContent =
        (gi.total_cells || 0) + "格 · 波速误差 " + Number(gi.max_wave_speed_adj_pct || 0).toFixed(2) + "% · " +
        Number(gi.elapsed_ms || 0).toFixed(1) + "ms";
    }

    var redTxt = mt.hammer_type === "opening_depressurization"
      ? ("降压 " + Number(mt.moc_min_drop_m || 0).toFixed(1) + "m")
      : ("削峰 " + Number(mt.peak_reduction_pct || 0).toFixed(1) + "%");
    $("wh-moc-metrics-grid").innerHTML =
      '<div class="stat-box"><div class="stat-k">理论 ΔH_J</div><div class="stat-v">+' + Number(mt.joukowsky_dh_m).toFixed(1) + ' m</div></div>' +
      '<div class="stat-box"><div class="stat-k">MOC 实算 ΔH</div><div class="stat-v">+' + Number(mt.moc_max_surge_m).toFixed(1) + ' m</div><div class="stat-k">' + escHtml(redTxt) + '</div></div>' +
      '<div class="stat-box"><div class="stat-k">最大 PN 利用率</div><div class="stat-v" style="color:' + (mt.max_pn_utilization_pct > 100 ? "#fca5a5" : (mt.max_pn_utilization_pct > 85 ? "#fcd34d" : "#6ee7b7")) + '">' + Number(mt.max_pn_utilization_pct).toFixed(1) + '%</div></div>' +
      '<div class="stat-box"><div class="stat-k">全段最高自由水头</div><div class="stat-v" style="color:#fca5a5">' + Number(mt.max_fh_m).toFixed(2) + ' m</div><div class="stat-k">' + formatStation(mt.max_fh_station_m) + '</div></div>' +
      '<div class="stat-box"><div class="stat-k">全段最低自由水头</div><div class="stat-v" style="color:' + (mt.min_fh_m < -4 ? "#fca5a5" : (mt.min_fh_m < -2 ? "#fcd34d" : "#7dd3fc")) + '">' + Number(mt.min_fh_m).toFixed(2) + ' m</div><div class="stat-k">' + formatStation(mt.min_fh_station_m) + '</div></div>' +
      '<div class="stat-box"><div class="stat-k">阀口稳态 / 峰值</div><div class="stat-v">' + Number(mt.valve_steady_fh_m).toFixed(1) + ' / ' + Number(mt.valve_max_fh_m).toFixed(1) + '</div><div class="stat-k">P_rated=' + Number(comp.rated_pressure_m).toFixed(1) + 'm</div></div>';

    // 防护前后对比盒
    var cmpBox = $("wh-moc-compare-box");
    var cmp = sim.protection_comparison;
    if (cmp && cmp.baseline && cmp.protected) {
      var b = cmp.baseline;
      var p = cmp.protected;
      var improvedTag = cmp.compliance_improved ? ' · <strong>已由不达标转为达标 ✓</strong>' : '';
      cmpBox.innerHTML =
        '<div class="wh-compare-title">防护措施前后对比（未防护线性基线 → 当前方案）</div>' +
        '<div>最高水头：' + Number(b.max_fh_m).toFixed(2) + 'm → <strong>' + Number(p.max_fh_m).toFixed(2) + 'm</strong>' +
        '（峰值削减 <strong>' + Number(cmp.peak_suppression_m).toFixed(2) + 'm / ' + Number(cmp.peak_suppression_pct).toFixed(1) + '%</strong>）</div>' +
        '<div>最低水头：' + Number(b.min_fh_m).toFixed(2) + 'm → <strong>' + Number(p.min_fh_m).toFixed(2) + 'm</strong>' +
        '（负压改善 <strong>' + (cmp.min_fh_improvement_m >= 0 ? "+" : "") + Number(cmp.min_fh_improvement_m).toFixed(2) + 'm</strong>）' + improvedTag + '</div>';
      cmpBox.classList.remove("hidden");
    } else {
      cmpBox.classList.add("hidden");
    }

    // 4 项规范红线逐条打勾/叉清单
    var checks = comp.checks || [];
    $("wh-moc-checks-list").innerHTML = checks.map(function (ck) {
      var stCls = !ck.passed ? "is-fail" : (ck.warning ? "is-warn" : "");
      var icCls = !ck.passed ? "fail" : (ck.warning ? "warn" : "ok");
      var icChar = !ck.passed ? "✕" : (ck.warning ? "⚠" : "✓");
      var extraVal = "";
      if (ck.measured_ratio !== undefined) extraVal = " (" + Number(ck.measured_ratio).toFixed(2) + "×)";
      else if (ck.pn_utilization_pct !== undefined) extraVal = " (" + Number(ck.pn_utilization_pct).toFixed(1) + "% PN)";
      var staStr = ck.worst_station_m !== undefined ? (" · 最不利桩号 " + formatStation(ck.worst_station_m)) : "";
      return '<div class="wh-check-item ' + stCls + '">' +
        '<div class="wh-check-top">' +
        '<span><span class="wh-check-icon ' + icCls + '">' + icChar + '</span>' + escHtml(ck.name) + '</span>' +
        '<span>' + Number(ck.measured_value).toFixed(2) + ' ' + escHtml(ck.measured_unit || "m") + escHtml(extraVal) + '</span>' +
        '</div>' +
        '<div class="wh-check-sub">' + escHtml(ck.clause) + ' · ' + escHtml(ck.limit_desc) + escHtml(staStr) + '</div>' +
        '</div>';
    }).join("");

    // 中文防护建议
    var recs = comp.recommendations_zh || [];
    $("wh-moc-recs").innerHTML = recs.map(function (txt) {
      return '<div class="wh-rec-item">' + escHtml(txt) + '</div>';
    }).join("");
  }

  async function handleExportWaterHammerReport() {
    if (!BACKEND_AVAILABLE) {
      showToast(OFFLINE_MOC_MSG, "warn");
      return;
    }
    var seg = state.whActiveSeg;
    var segLabel = seg ? (seg.up_valve_number + "_" + seg.down_valve_number) : "最高风险段";
    var fname = "水锤计算书_" + segLabel + "_" + state.bundle.meta.baseline_hash + ".xlsx";
    var payload = buildWhSimPayload();
    payload.format = "xlsx";
    payload.include_batch_summary = true;
    await postBackendDownload(
      "/api/export/water-hammer-report",
      payload,
      fname,
      "已导出 GB/T 50265-2022 正式水锤计算书 Excel"
    );
  }

  // -------------------------------------------------------------------------
  // 12.3 底部双视图切换 & 高分屏水锤瞬态双图 Canvas（60% 包络 + 40% 过程线）
  // -------------------------------------------------------------------------
  function updateWhChartHeader() {
    var sim = state.whMocRes;
    var titleEl = $("wh-chart-title");
    var vTag = $("wh-chart-verdict-tag");
    var metaEl = $("wh-chart-meta");
    if (!titleEl || !metaEl) return;
    if (!sim || !sim.segment || !sim.metrics) {
      titleEl.textContent = "水锤瞬态：尚未运行 MOC";
      if (vTag) vTag.classList.add("hidden");
      metaEl.textContent = "请在右侧【水锤计算】页选择阀间段并运行 MOC 仿真";
      return;
    }
    var seg = sim.segment;
    var mt = sim.metrics;
    var cfg = sim.operation_config || {};
    var risk = (sim.compliance && sim.compliance.risk_level) || "";
    titleEl.textContent = "水锤瞬态：" + seg.up_valve_number + " → " + seg.down_valve_number;
    if (vTag) {
      vTag.classList.remove("hidden");
      vTag.className = "mini-tag " + (risk === "不满足规范" ? "tag-danger" : (risk === "预警(需防护)" ? "tag-warn" : "tag-ok"));
      vTag.textContent = risk;
    }
    var opZh = cfg.operation === "open" ? "开阀" : "关阀";
    var cmZh = cfg.closure_mode === "two_stage" ? "两阶段缓闭" : "线性";
    metaEl.textContent =
      opZh + " " + Number(cfg.action_time_s || 0).toFixed(1) + "s (" + cmZh + ") · Tr=" +
      Number(mt.phase_time_tr_s).toFixed(2) + "s · H_max=" + Number(mt.max_fh_m).toFixed(1) +
      "m / H_min=" + Number(mt.min_fh_m).toFixed(1) + "m";
  }

  function switchBottomView(viewName) {
    state.bottomView = viewName === "wh_moc" ? "wh_moc" : "profile";
    document.querySelectorAll("#bottom-view-tabs .seg-btn").forEach(function (b) {
      b.classList.toggle("active", b.dataset.bview === state.bottomView);
    });
    var isWh = state.bottomView === "wh_moc";
    if ($("profile-header-prof")) $("profile-header-prof").classList.toggle("hidden", isWh);
    if ($("profile-header-wh")) $("profile-header-wh").classList.toggle("hidden", !isWh);
    if ($("profile-canvas-wrap")) $("profile-canvas-wrap").classList.toggle("hidden", isWh);
    if ($("wh-charts-wrap")) $("wh-charts-wrap").classList.toggle("hidden", !isWh);

    if (isWh) {
      if ($("bview-wh-dot")) $("bview-wh-dot").classList.add("hidden");
      updateWhChartHeader();
      requestAnimationFrame(renderWhCharts);
    } else {
      requestAnimationFrame(renderProfileCanvas);
    }
  }

  function initWhChartsCanvases() {
    whChartsView.envCanvas = $("wh-env-canvas");
    whChartsView.tsCanvas = $("wh-ts-canvas");
    if (whChartsView.envCanvas) {
      whChartsView.envCtx = whChartsView.envCanvas.getContext("2d");
      whChartsView.envCanvas.addEventListener("mousemove", function (ev) {
        var rect = whChartsView.envCanvas.getBoundingClientRect();
        whChartsView.envHoverX = ev.clientX - rect.left;
        renderWhEnvCanvas();
      });
      whChartsView.envCanvas.addEventListener("mouseleave", function () {
        whChartsView.envHoverX = null;
        if ($("wh-env-readout")) $("wh-env-readout").classList.add("hidden");
        renderWhEnvCanvas();
      });
    }
    if (whChartsView.tsCanvas) {
      whChartsView.tsCtx = whChartsView.tsCanvas.getContext("2d");
      whChartsView.tsCanvas.addEventListener("mousemove", function (ev) {
        var rect = whChartsView.tsCanvas.getBoundingClientRect();
        whChartsView.tsHoverX = ev.clientX - rect.left;
        renderWhTsCanvas();
      });
      whChartsView.tsCanvas.addEventListener("mouseleave", function () {
        whChartsView.tsHoverX = null;
        if ($("wh-ts-readout")) $("wh-ts-readout").classList.add("hidden");
        renderWhTsCanvas();
      });
    }
  }

  function renderWhCharts() {
    updateWhChartHeader();
    var emptyEl = $("wh-charts-empty");
    if (!state.whMocRes || !state.whMocRes.spatial_profile || !state.whMocRes.valve_time_series) {
      if (emptyEl) emptyEl.classList.remove("hidden");
      return;
    }
    if (emptyEl) emptyEl.classList.add("hidden");
    renderWhEnvCanvas();
    renderWhTsCanvas();
  }

  function interpArrayAt(xs, ys, xTarget) {
    if (!xs || !ys || !xs.length) return 0;
    if (xTarget <= xs[0]) return ys[0];
    var last = xs.length - 1;
    if (xTarget >= xs[last]) return ys[last];
    var lo = 0, hi = last;
    while (hi - lo > 1) {
      var mid = (lo + hi) >> 1;
      if (xs[mid] <= xTarget) lo = mid;
      else hi = mid;
    }
    var span = xs[hi] - xs[lo];
    var t = span > 1e-9 ? (xTarget - xs[lo]) / span : 0;
    return ys[lo] + (ys[hi] - ys[lo]) * t;
  }

  function renderWhEnvCanvas() {
    var sim = state.whMocRes;
    var canvas = whChartsView.envCanvas;
    var box = $("wh-env-box");
    if (!sim || !sim.spatial_profile || !canvas || !box) return;

    var w = box.clientWidth;
    var h = box.clientHeight;
    if (w < 30 || h < 30) return;
    var dpr = Math.min(window.devicePixelRatio || 1, 2);
    if (canvas.width !== Math.floor(w * dpr) || canvas.height !== Math.floor(h * dpr)) {
      canvas.width = Math.floor(w * dpr);
      canvas.height = Math.floor(h * dpr);
    }

    var ctx = whChartsView.envCtx;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, w, h);

    var sp = sim.spatial_profile;
    var sta = sp.station_m || [];
    if (sta.length < 2) return;
    var pipeZ = sp.pipe_elev_m;
    var gndZ = sp.ground_elev_m;
    var stHgl = sp.steady_hgl_m;
    var hMax = sp.hgl_max_m;
    var hMin = sp.hgl_min_m;
    var pnM = sp.pn_m;
    var base = sim.protection_comparison && sim.protection_comparison.baseline;
    var hasBase = !!(base && Array.isArray(base.fh_max_m) && base.fh_max_m.length === sta.length);

    var pad = whChartsView.envPad;
    var plotW = Math.max(20, w - pad.left - pad.right);
    var plotH = Math.max(20, h - pad.top - pad.bottom);

    var minSta = sta[0];
    var maxSta = Math.max(minSta + 1.0, sta[sta.length - 1]);
    var minY = Infinity, maxY = -Infinity;
    for (var i = 0; i < sta.length; i++) {
      var pnLine = pipeZ[i] + pnM[i];
      var neg4Line = pipeZ[i] - 4.0;
      minY = Math.min(minY, pipeZ[i], gndZ[i], hMin[i], neg4Line);
      maxY = Math.max(maxY, gndZ[i], stHgl[i], hMax[i], pnLine);
      if (hasBase) {
        maxY = Math.max(maxY, pipeZ[i] + base.fh_max_m[i]);
        minY = Math.min(minY, pipeZ[i] + base.fh_min_m[i]);
      }
    }
    var yMargin = Math.max(4.0, (maxY - minY) * 0.08);
    minY -= yMargin;
    maxY += yMargin;

    function sx(xVal) { return pad.left + ((xVal - minSta) / (maxSta - minSta)) * plotW; }
    function sy(yVal) { return pad.top + (1.0 - (yVal - minY) / (maxY - minY)) * plotH; }

    // 网格与坐标轴
    ctx.strokeStyle = "rgba(148, 163, 184, 0.12)";
    ctx.lineWidth = 1;
    ctx.fillStyle = "#94a3b8";
    ctx.font = "10px Consolas, Microsoft YaHei, sans-serif";

    var yTicks = 4;
    for (var yt = 0; yt <= yTicks; yt++) {
      var yv = minY + (yt / yTicks) * (maxY - minY);
      var yy = sy(yv);
      ctx.beginPath();
      ctx.moveTo(pad.left, yy);
      ctx.lineTo(pad.left + plotW, yy);
      ctx.stroke();
      ctx.textAlign = "right";
      ctx.textBaseline = "middle";
      ctx.fillText(yv.toFixed(0) + "m", pad.left - 5, yy);
    }
    var xTicks = Math.min(6, Math.max(3, Math.floor(plotW / 100)));
    for (var xt = 0; xt <= xTicks; xt++) {
      var xv = minSta + (xt / xTicks) * (maxSta - minSta);
      var xx = sx(xv);
      ctx.beginPath();
      ctx.moveTo(xx, pad.top);
      ctx.lineTo(xx, pad.top + plotH);
      ctx.stroke();
      ctx.textAlign = "center";
      ctx.textBaseline = "top";
      ctx.fillText(formatStation(xv), xx, pad.top + plotH + 5);
    }

    function drawCurve(yArr, color, width, dash) {
      ctx.save();
      if (dash) ctx.setLineDash(dash);
      ctx.beginPath();
      for (var k = 0; k < sta.length; k++) {
        var px = sx(sta[k]), py = sy(yArr[k]);
        if (k === 0) ctx.moveTo(px, py); else ctx.lineTo(px, py);
      }
      ctx.strokeStyle = color;
      ctx.lineWidth = width;
      ctx.stroke();
      ctx.restore();
    }

    // 1) 原地面线浅棕填充 + 边线
    ctx.beginPath();
    ctx.moveTo(sx(sta[0]), pad.top + plotH);
    for (var gi = 0; gi < sta.length; gi++) ctx.lineTo(sx(sta[gi]), sy(gndZ[gi]));
    ctx.lineTo(sx(sta[sta.length - 1]), pad.top + plotH);
    ctx.closePath();
    ctx.fillStyle = "rgba(180, 131, 86, 0.16)";
    ctx.fill();
    drawCurve(gndZ, "#b48356", 1.2, null);

    // 2) 管中心线（灰）
    drawCurve(pipeZ, "#94a3b8", 1.8, null);

    // 3) 管材 PN 承压红线（橙红点划线）& -4.0m 负压红线（洋红虚线）
    var pnLineArr = new Array(sta.length);
    var neg4Arr = new Array(sta.length);
    for (var pi = 0; pi < sta.length; pi++) {
      pnLineArr[pi] = pipeZ[pi] + pnM[pi];
      neg4Arr[pi] = pipeZ[pi] - 4.0;
    }
    drawCurve(pnLineArr, "#f97316", 1.5, [8, 3, 2, 3]);
    drawCurve(neg4Arr, "#e879f9", 1.3, [5, 4]);

    // 4) 稳态 HGL（白蓝虚线）
    drawCurve(stHgl, "#bae6fd", 1.4, [6, 4]);

    // 5) 防护对比：未防护基准包络（淡灰虚线）
    if (hasBase) {
      var bMaxH = new Array(sta.length);
      var bMinH = new Array(sta.length);
      for (var bi = 0; bi < sta.length; bi++) {
        bMaxH[bi] = pipeZ[bi] + base.fh_max_m[bi];
        bMinH[bi] = pipeZ[bi] + base.fh_min_m[bi];
      }
      drawCurve(bMaxH, "rgba(203, 213, 225, 0.55)", 1.3, [4, 3]);
      drawCurve(bMinH, "rgba(148, 163, 184, 0.48)", 1.2, [3, 3]);
    }

    // 6) MOC 最高/最低水压包络（鲜红实线 + 亮青实线）
    drawCurve(hMax, "#ef4444", 2.2, null);
    drawCurve(hMin, "#22d3ee", 2.0, null);

    // 7) 标注起终阀门井与极值点
    var mt = sim.metrics;
    var xMaxP = sx(mt.max_fh_station_m);
    var yMaxP = sy(interpArrayAt(sta, hMax, mt.max_fh_station_m));
    ctx.fillStyle = "#ef4444";
    ctx.beginPath(); ctx.arc(xMaxP, yMaxP, 3.8, 0, Math.PI * 2); ctx.fill();

    var xMinP = sx(mt.min_fh_station_m);
    var yMinP = sy(interpArrayAt(sta, hMin, mt.min_fh_station_m));
    ctx.fillStyle = "#22d3ee";
    ctx.beginPath(); ctx.arc(xMinP, yMinP, 3.8, 0, Math.PI * 2); ctx.fill();

    // 8) 鼠标悬停游标与精确读数
    var ro = $("wh-env-readout");
    if (whChartsView.envHoverX !== null && whChartsView.envHoverX >= pad.left && whChartsView.envHoverX <= pad.left + plotW) {
      var hx = whChartsView.envHoverX;
      var hSta = minSta + ((hx - pad.left) / plotW) * (maxSta - minSta);
      var pz = interpArrayAt(sta, pipeZ, hSta);
      var sH = interpArrayAt(sta, stHgl, hSta);
      var mxH = interpArrayAt(sta, hMax, hSta);
      var mnH = interpArrayAt(sta, hMin, hSta);
      var pnV = interpArrayAt(sta, pnM, hSta);

      ctx.save();
      ctx.setLineDash([4, 3]);
      ctx.strokeStyle = "#00f5ff";
      ctx.lineWidth = 1.1;
      ctx.beginPath();
      ctx.moveTo(hx, pad.top);
      ctx.lineTo(hx, pad.top + plotH);
      ctx.stroke();
      ctx.restore();

      ctx.fillStyle = "#ef4444"; ctx.beginPath(); ctx.arc(hx, sy(mxH), 3.5, 0, Math.PI * 2); ctx.fill();
      ctx.fillStyle = "#22d3ee"; ctx.beginPath(); ctx.arc(hx, sy(mnH), 3.5, 0, Math.PI * 2); ctx.fill();

      if (ro) {
        var baseTxt = "";
        if (hasBase) {
          var bMxFh = interpArrayAt(sta, base.fh_max_m, hSta);
          baseTxt = " | 基准高:" + bMxFh.toFixed(1) + "m";
        }
        ro.textContent =
          formatStation(hSta) + " · 管心" + pz.toFixed(1) + "m · 稳态" + (sH - pz).toFixed(1) +
          "m · H_max=" + (mxH - pz).toFixed(1) + "m(标高" + mxH.toFixed(1) + ") · H_min=" +
          (mnH - pz).toFixed(1) + "m · PN=" + pnV.toFixed(0) + "m" + baseTxt;
        ro.classList.remove("hidden");
      }
    } else if (ro) {
      ro.classList.add("hidden");
    }
  }

  function renderWhTsCanvas() {
    var sim = state.whMocRes;
    var canvas = whChartsView.tsCanvas;
    var box = $("wh-ts-box");
    if (!sim || !sim.valve_time_series || !canvas || !box) return;

    var w = box.clientWidth;
    var h = box.clientHeight;
    if (w < 30 || h < 30) return;
    var dpr = Math.min(window.devicePixelRatio || 1, 2);
    if (canvas.width !== Math.floor(w * dpr) || canvas.height !== Math.floor(h * dpr)) {
      canvas.width = Math.floor(w * dpr);
      canvas.height = Math.floor(h * dpr);
    }

    var ctx = whChartsView.tsCtx;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, w, h);

    var ts = sim.valve_time_series;
    var tArr = ts.time_s || [];
    if (tArr.length < 2) return;
    var fhArr = ts.valve_fh_m || [];
    var tauArr = ts.tau || [];
    var qArr = ts.valve_q_ls || [];
    var relQArr = ts.relief_q_ls || [];
    var base = sim.protection_comparison && sim.protection_comparison.baseline;
    var hasBase = !!(base && Array.isArray(base.time_s) && Array.isArray(base.valve_fh_m) && base.time_s.length >= 2);

    var pad = whChartsView.tsPad;
    var plotW = Math.max(20, w - pad.left - pad.right);
    var plotH = Math.max(20, h - pad.top - pad.bottom);

    var minT = tArr[0];
    var maxT = Math.max(minT + 0.5, tArr[tArr.length - 1]);
    var minFh = Infinity, maxFh = -Infinity;
    for (var i = 0; i < fhArr.length; i++) {
      if (fhArr[i] < minFh) minFh = fhArr[i];
      if (fhArr[i] > maxFh) maxFh = fhArr[i];
    }
    if (hasBase) {
      for (var bi = 0; bi < base.valve_fh_m.length; bi++) {
        if (base.valve_fh_m[bi] < minFh) minFh = base.valve_fh_m[bi];
        if (base.valve_fh_m[bi] > maxFh) maxFh = base.valve_fh_m[bi];
      }
    }
    var steadyFh = Number(sim.metrics.valve_steady_fh_m || 0);
    minFh = Math.min(minFh, steadyFh);
    maxFh = Math.max(maxFh, steadyFh);
    var fhMargin = Math.max(3.0, (maxFh - minFh) * 0.12);
    minFh -= fhMargin;
    maxFh += fhMargin;

    function sx(tVal) { return pad.left + ((tVal - minT) / (maxT - minT)) * plotW; }
    function syL(fhVal) { return pad.top + (1.0 - (fhVal - minFh) / (maxFh - minFh)) * plotH; }
    function syR(tauVal) { return pad.top + (1.0 - Math.max(0, Math.min(1, tauVal))) * plotH; }

    // 网格 + 左轴 (fh) + 右轴 (tau 0~100%)
    ctx.strokeStyle = "rgba(148, 163, 184, 0.12)";
    ctx.lineWidth = 1;
    ctx.font = "10px Consolas, Microsoft YaHei, sans-serif";
    var yTicks = 4;
    for (var yt = 0; yt <= yTicks; yt++) {
      var frac = yt / yTicks;
      var yv = minFh + frac * (maxFh - minFh);
      var yy = syL(yv);
      ctx.beginPath();
      ctx.moveTo(pad.left, yy);
      ctx.lineTo(pad.left + plotW, yy);
      ctx.stroke();

      ctx.fillStyle = "#fca5a5";
      ctx.textAlign = "right";
      ctx.textBaseline = "middle";
      ctx.fillText(yv.toFixed(0) + "m", pad.left - 5, yy);

      ctx.fillStyle = "#fcd34d";
      ctx.textAlign = "left";
      ctx.fillText(Math.round(frac * 100) + "%", pad.left + plotW + 5, yy);
    }

    var xTicks = Math.min(6, Math.max(3, Math.floor(plotW / 70)));
    ctx.fillStyle = "#94a3b8";
    for (var xt = 0; xt <= xTicks; xt++) {
      var tv = minT + (xt / xTicks) * (maxT - minT);
      var xx = sx(tv);
      ctx.beginPath();
      ctx.moveTo(xx, pad.top);
      ctx.lineTo(xx, pad.top + plotH);
      ctx.stroke();
      ctx.textAlign = "center";
      ctx.textBaseline = "top";
      ctx.fillText(tv.toFixed(1) + "s", xx, pad.top + plotH + 5);
    }

    // 稳态参考横虚线
    ctx.save();
    ctx.setLineDash([5, 4]);
    ctx.strokeStyle = "rgba(186, 230, 253, 0.55)";
    ctx.lineWidth = 1.1;
    ctx.beginPath();
    ctx.moveTo(pad.left, syL(steadyFh));
    ctx.lineTo(pad.left + plotW, syL(steadyFh));
    ctx.stroke();

    // -4.0m 负压红线（若在范围内）
    if (-4.0 >= minFh && -4.0 <= maxFh) {
      ctx.strokeStyle = "rgba(232, 121, 249, 0.65)";
      ctx.beginPath();
      ctx.moveTo(pad.left, syL(-4.0));
      ctx.lineTo(pad.left + plotW, syL(-4.0));
      ctx.stroke();
    }

    // 相长 Tr 竖向参考线
    var trS = Number(sim.metrics.phase_time_tr_s || 0);
    if (trS > minT && trS < maxT) {
      var xTr = sx(trS);
      ctx.strokeStyle = "#22d3ee";
      ctx.lineWidth = 1.2;
      ctx.setLineDash([4, 3]);
      ctx.beginPath();
      ctx.moveTo(xTr, pad.top);
      ctx.lineTo(xTr, pad.top + plotH);
      ctx.stroke();
      ctx.fillStyle = "#67e8f9";
      ctx.textAlign = "left";
      ctx.textBaseline = "top";
      ctx.fillText("Tr=" + trS.toFixed(2) + "s", Math.min(xTr + 3, pad.left + plotW - 46), pad.top + 2);
    }

    // 阀门动作完成时刻 Ts/To 竖向参考线
    var actS = Number((sim.operation_config && sim.operation_config.action_time_s) || 0);
    if (actS > minT && actS < maxT) {
      var xAct = sx(actS);
      ctx.strokeStyle = "rgba(251, 191, 36, 0.55)";
      ctx.lineWidth = 1.0;
      ctx.setLineDash([2, 3]);
      ctx.beginPath();
      ctx.moveTo(xAct, pad.top);
      ctx.lineTo(xAct, pad.top + plotH);
      ctx.stroke();
    }
    ctx.restore();

    // 未防护基准阀口水头曲线（淡灰虚线）
    if (hasBase) {
      ctx.save();
      ctx.setLineDash([4, 3]);
      ctx.beginPath();
      for (var b2 = 0; b2 < base.time_s.length; b2++) {
        var bx = sx(base.time_s[b2]), by = syL(base.valve_fh_m[b2]);
        if (b2 === 0) ctx.moveTo(bx, by); else ctx.lineTo(bx, by);
      }
      ctx.strokeStyle = "rgba(203, 213, 225, 0.58)";
      ctx.lineWidth = 1.4;
      ctx.stroke();
      ctx.restore();
    }

    // 阀门开度 τ(t)（琥珀黄实线，右轴 0~100%）
    ctx.beginPath();
    for (var ti = 0; ti < tArr.length; ti++) {
      var tx = sx(tArr[ti]), ty = syR(tauArr[ti]);
      if (ti === 0) ctx.moveTo(tx, ty); else ctx.lineTo(tx, ty);
    }
    ctx.strokeStyle = "#fbbf24";
    ctx.lineWidth = 1.8;
    ctx.stroke();

    // 阀口自由水头 fh_valve(t)（鲜红实线，左轴）
    ctx.beginPath();
    for (var fi = 0; fi < tArr.length; fi++) {
      var fx = sx(tArr[fi]), fy = syL(fhArr[fi]);
      if (fi === 0) ctx.moveTo(fx, fy); else ctx.lineTo(fx, fy);
    }
    ctx.strokeStyle = "#ef4444";
    ctx.lineWidth = 2.2;
    ctx.stroke();

    // 鼠标悬停游标与读数
    var ro = $("wh-ts-readout");
    if (whChartsView.tsHoverX !== null && whChartsView.tsHoverX >= pad.left && whChartsView.tsHoverX <= pad.left + plotW) {
      var hx = whChartsView.tsHoverX;
      var ht = minT + ((hx - pad.left) / plotW) * (maxT - minT);
      var hFh = interpArrayAt(tArr, fhArr, ht);
      var hTau = interpArrayAt(tArr, tauArr, ht);
      var hQ = interpArrayAt(tArr, qArr, ht);
      var hRel = relQArr.length ? interpArrayAt(tArr, relQArr, ht) : 0;

      ctx.save();
      ctx.setLineDash([4, 3]);
      ctx.strokeStyle = "#00f5ff";
      ctx.lineWidth = 1.1;
      ctx.beginPath();
      ctx.moveTo(hx, pad.top);
      ctx.lineTo(hx, pad.top + plotH);
      ctx.stroke();
      ctx.restore();

      ctx.fillStyle = "#ef4444"; ctx.beginPath(); ctx.arc(hx, syL(hFh), 3.6, 0, Math.PI * 2); ctx.fill();
      ctx.fillStyle = "#fbbf24"; ctx.beginPath(); ctx.arc(hx, syR(hTau), 3.2, 0, Math.PI * 2); ctx.fill();

      if (ro) {
        var extra = hRel > 0.001 ? (" · 泄压" + hRel.toFixed(2) + "L/s") : "";
        if (hasBase) extra += " · 基准" + interpArrayAt(base.time_s, base.valve_fh_m, ht).toFixed(1) + "m";
        ro.textContent =
          "t=" + ht.toFixed(2) + "s · τ=" + (hTau * 100).toFixed(0) + "% · fh=" + hFh.toFixed(2) +
          "m · Q=" + hQ.toFixed(2) + "L/s" + extra;
        ro.classList.remove("hidden");
      }
    } else if (ro) {
      ro.classList.add("hidden");
    }
  }

  // -------------------------------------------------------------------------
  // 12.4 绑定水锤计算、节点阀门井入口、底部双图与 3D 聚焦全部交互事件
  // -------------------------------------------------------------------------
  function bindWaterHammerMocEvents() {
    // 1) 节点编辑器中的阀门井专属快捷按钮
    var btnNodeAsValve = $("btn-node-set-wh-valve");
    if (btnNodeAsValve) {
      btnNodeAsValve.addEventListener("click", function () {
        var ni = state.selectedNodeIdx;
        if (ni === null || !state.bundle.nodes[ni]) return;
        var nd = state.bundle.nodes[ni];
        if (!isValveWellNode(nd)) {
          showToast("仅阀门井节点支持阀门启闭水锤操作", "warn");
          return;
        }
        var vw = state.whValveMap[ni];
        if (!vw || vw.upstream_valve_idx === null) {
          showToast(nd.node_number + " 为最上游起点阀门井，请设为水锤段起点", "warn");
          return;
        }
        switchRightTab("waterhammer");
        selectValveSegmentAndRun(vw.upstream_valve_idx, ni, { focus3d: true, runMoc: true, switchToCharts: true });
      });
    }

    var btnNodeAsUp = $("btn-node-set-wh-up");
    if (btnNodeAsUp) {
      btnNodeAsUp.addEventListener("click", function () {
        var ni = state.selectedNodeIdx;
        if (ni === null || !state.bundle.nodes[ni]) return;
        var nd = state.bundle.nodes[ni];
        if (!isValveWellNode(nd)) {
          showToast("仅阀门井节点可设为水锤段起点", "warn");
          return;
        }
        var vw = state.whValveMap[ni];
        if (!vw || !vw.downstream_valve_idxs.length) {
          showToast(nd.node_number + " 下游无其他拓扑可达阀门井", "warn");
          return;
        }
        var dnIdx = vw.direct_downstream_valve_idxs.length > 0
          ? vw.direct_downstream_valve_idxs[0]
          : vw.downstream_valve_idxs[0];
        switchRightTab("waterhammer");
        selectValveSegmentAndRun(ni, dnIdx, { focus3d: true, runMoc: false });
        showToast("已将 " + nd.node_number + " 设为水锤段上游起点", "success");
      });
    }

    // 2) 上下游阀门井联动下拉框
    var upSel = $("wh-up-valve");
    if (upSel) {
      upSel.addEventListener("change", function (ev) {
        var val = parseInt(ev.target.value, 10);
        state.whUpValveIdx = Number.isFinite(val) ? val : null;
        state.whSegMinTimeRes = null;
        renderWhSegMinTimeBox();
        updateWhDownValveOptions(true);
        renderWhBatchTable();
        if (state.whFocus3D) updateAll3DVisuals();
      });
    }
    var dnSel = $("wh-down-valve");
    if (dnSel) {
      dnSel.addEventListener("change", function (ev) {
        var val = parseInt(ev.target.value, 10);
        state.whDownValveIdx = Number.isFinite(val) ? val : null;
        state.whSegMinTimeRes = null;
        renderWhSegMinTimeBox();
        state.whActiveSeg = computeLocalValveSegmentMeta(state.whUpValveIdx, state.whDownValveIdx);
        updateWhSegmentMetaUI();
        updateHammerTypeBadge();
        renderWhBatchTable();
        if (state.whFocus3D) {
          updateAll3DVisuals();
          if (state.whActiveSeg) focusOnNodesBox(state.whActiveSeg.node_idxs);
        }
      });
    }

    // 3) 3D 聚焦按钮 & 悬浮退出条
    var btnFocus3d = $("btn-wh-focus-3d");
    if (btnFocus3d) {
      btnFocus3d.addEventListener("click", function () {
        if (!state.whActiveSeg) {
          showToast("请先选择有效的阀间水锤段", "warn");
          return;
        }
        setWaterHammerFocus3D(!state.whFocus3D, !state.whFocus3D);
      });
    }
    var btnChartFocus = $("btn-wh-chart-focus3d");
    if (btnChartFocus) {
      btnChartFocus.addEventListener("click", function () {
        if (!state.whActiveSeg) {
          showToast("请先选择有效的阀间水锤段", "warn");
          return;
        }
        setWaterHammerFocus3D(!state.whFocus3D, !state.whFocus3D);
      });
    }
    var btnExitFocus = $("btn-exit-wh-focus");
    if (btnExitFocus) {
      btnExitFocus.addEventListener("click", function () { setWaterHammerFocus3D(false, false); });
    }

    // 4) 全网阀间排查、全网统一关阀时间批量重算、全网最短关闭时间反算 & 风险筛选徽章
    var btnScreenAll = $("btn-wh-screen-all");
    if (btnScreenAll) {
      btnScreenAll.addEventListener("click", function () { runBatchValveScreening(false); });
    }
    var inpBatchTs = $("wh-batch-ts-input");
    if (inpBatchTs) {
      inpBatchTs.addEventListener("change", function () { readBatchCloseTimeInput(); });
    }
    var btnBatchRun = $("btn-wh-batch-run");
    if (btnBatchRun) {
      btnBatchRun.addEventListener("click", function () {
        var ts = readBatchCloseTimeInput();
        runBatchValveScreening(false, ts);
      });
    }
    var btnNetMinTime = $("btn-wh-net-mintime");
    if (btnNetMinTime) {
      btnNetMinTime.addEventListener("click", function () { runNetworkMinCloseTime(); });
    }
    document.querySelectorAll("#wh-seg-filter-group .wh-filter-pill").forEach(function (pill) {
      pill.addEventListener("click", function () {
        state.whBatchFilter = pill.dataset.whf || "all";
        document.querySelectorAll("#wh-seg-filter-group .wh-filter-pill").forEach(function (p) {
          p.classList.toggle("active", p === pill);
        });
        renderWhBatchTable();
      });
    });

    // 5) 操作类型 & 启闭规律分段按钮
    document.querySelectorAll("#wh-op-group .seg-btn").forEach(function (btn) {
      btn.addEventListener("click", function () {
        state.whMocCfg.operation = btn.dataset.op === "open" ? "open" : "close";
        document.querySelectorAll("#wh-op-group .seg-btn").forEach(function (b) {
          b.classList.toggle("active", b === btn);
        });
        updateHammerTypeBadge();
      });
    });
    document.querySelectorAll("#wh-closure-group .seg-btn").forEach(function (btn) {
      btn.addEventListener("click", function () {
        state.whMocCfg.closureMode = btn.dataset.cm === "two_stage" ? "two_stage" : "linear";
        document.querySelectorAll("#wh-closure-group .seg-btn").forEach(function (b) {
          b.classList.toggle("active", b === btn);
        });
        var tsWrap = $("wh-two-stage-wrap");
        if (tsWrap) tsWrap.classList.toggle("hidden", state.whMocCfg.closureMode !== "two_stage");
      });
    });

    var inpRatio = $("wh-stage1-ratio");
    if (inpRatio) {
      inpRatio.addEventListener("change", function (ev) {
        var v = Math.max(5, Math.min(95, parseFloat(ev.target.value) || 30));
        ev.target.value = String(v);
        state.whMocCfg.stage1TimeRatio = v / 100.0;
      });
    }
    var inpTau = $("wh-stage1-tau");
    if (inpTau) {
      inpTau.addEventListener("change", function (ev) {
        var v = Math.max(5, Math.min(95, parseFloat(ev.target.value) || 30));
        ev.target.value = String(v);
        state.whMocCfg.stage1Tau = v / 100.0;
      });
    }

    // 6) 动作历时输入 + 快捷滑块双向联动
    var inpTime = $("wh-action-time");
    var sldTime = $("wh-action-time-slider");
    function setActionTimeVal(rawVal) {
      var v = parseFloat(rawVal);
      if (!Number.isFinite(v) || v < 0.1) v = 0.1;
      if (v > 120) v = 120;
      state.whMocCfg.actionTimeS = v;
      if (inpTime) inpTime.value = String(Math.round(v * 10) / 10);
      if (sldTime) sldTime.value = String(Math.max(0.5, Math.min(60, v)));
      updateHammerTypeBadge();
    }
    if (inpTime) {
      inpTime.addEventListener("input", function (ev) {
        var v = parseFloat(ev.target.value);
        if (Number.isFinite(v) && v >= 0.1) {
          state.whMocCfg.actionTimeS = v;
          if (sldTime) sldTime.value = String(Math.max(0.5, Math.min(60, v)));
          updateHammerTypeBadge();
        }
      });
      inpTime.addEventListener("change", function (ev) { setActionTimeVal(ev.target.value); });
    }
    if (sldTime) {
      sldTime.addEventListener("input", function (ev) { setActionTimeVal(ev.target.value); });
    }

    // 7) 额定工作压力 & 防护措施复选框
    var inpRated = $("wh-rated-pressure");
    if (inpRated) {
      inpRated.addEventListener("change", function (ev) {
        var raw = String(ev.target.value || "").trim();
        var v = parseFloat(raw);
        state.whMocCfg.ratedPressureM = (raw && Number.isFinite(v) && v > 0) ? v : null;
      });
    }
    var chkAir = $("wh-air-valve");
    if (chkAir) {
      chkAir.addEventListener("change", function (ev) {
        state.whMocCfg.airValveEnabled = !!ev.target.checked;
      });
    }
    var chkRel = $("wh-relief-valve");
    var inpRelSet = $("wh-relief-set");
    if (chkRel) {
      chkRel.addEventListener("change", function (ev) {
        state.whMocCfg.reliefValveEnabled = !!ev.target.checked;
        if (inpRelSet) inpRelSet.disabled = !state.whMocCfg.reliefValveEnabled;
      });
    }
    if (inpRelSet) {
      inpRelSet.addEventListener("change", function (ev) {
        var raw = String(ev.target.value || "").trim();
        var v = parseFloat(raw);
        state.whMocCfg.reliefSetFhM = (raw && Number.isFinite(v) && v > 0) ? v : null;
      });
    }
    var chkCmp = $("wh-compare-prot");
    if (chkCmp) {
      chkCmp.addEventListener("change", function (ev) {
        state.whMocCfg.compareProtection = !!ev.target.checked;
      });
    }

    // 8) 主操作按钮
    var btnRunMoc = $("btn-wh-run-moc");
    if (btnRunMoc) {
      btnRunMoc.addEventListener("click", function () {
        if (!state.whFocus3D && state.whActiveSeg) setWaterHammerFocus3D(true, true);
        runMocSimulation({ switchToCharts: false });
      });
    }
    var btnSegMinTime = $("btn-wh-seg-mintime");
    if (btnSegMinTime) {
      btnSegMinTime.addEventListener("click", function () { runSegmentMinCloseTime(); });
    }
    var btnOpenCharts = $("btn-wh-open-charts");
    if (btnOpenCharts) {
      btnOpenCharts.addEventListener("click", function () {
        switchBottomView("wh_moc");
        if (!state.whMocRes && BACKEND_AVAILABLE && state.whActiveSeg) {
          runMocSimulation({ switchToCharts: true });
        }
      });
    }
    var btnExportRep = $("btn-wh-export-report");
    if (btnExportRep) btnExportRep.addEventListener("click", handleExportWaterHammerReport);
    var btnChartExport = $("btn-wh-chart-export");
    if (btnChartExport) btnChartExport.addEventListener("click", handleExportWaterHammerReport);
    var btnExportJsonTop = $("btn-wh-export-moc-json");
    if (btnExportJsonTop) btnExportJsonTop.addEventListener("click", handleExportMocPackage);

    // 9) 底部视图切换标签（工程纵断面 ↔ 水锤瞬态曲线 MOC）
    document.querySelectorAll("#bottom-view-tabs .seg-btn").forEach(function (btn) {
      btn.addEventListener("click", function () {
        switchBottomView(btn.dataset.bview);
      });
    });

    // 10) 可折叠旧版茹科夫斯基初筛子区
    var legToggle = $("wh-legacy-toggle");
    if (legToggle) {
      legToggle.addEventListener("click", function () {
        var body = $("wh-legacy-body");
        var txt = $("wh-legacy-toggle-txt");
        if (!body) return;
        var collapsed = body.classList.toggle("hidden");
        if (txt) txt.textContent = collapsed ? "点击展开 ▸" : "点击折叠 ▾";
      });
    }
  }

  // =========================================================================
  // 14. v1.7 3D / 2D 高清卫星底图 & 第三方 .ovmap 自定义地图引擎
  // =========================================================================
  var BASEMAP_PREFS_KEY = "wb_basemap_prefs_v17";
  var OVMAP_PACK_KEY = "wb_ovmap_pack_v17";

  function loadOvmapPackFromStorage() {
    try {
      var raw = localStorage.getItem(OVMAP_PACK_KEY);
      if (raw) {
        var obj = JSON.parse(raw);
        if (obj && Array.isArray(obj.regular_sources)) return obj;
      }
    } catch (_) {}
    return null;
  }

  function saveOvmapPackToStorage(pack) {
    try {
      if (!pack) {
        localStorage.removeItem(OVMAP_PACK_KEY);
      } else {
        localStorage.setItem(OVMAP_PACK_KEY, JSON.stringify(pack));
      }
    } catch (_) {}
  }

  function getActiveProjectIdSafe() {
    return (state.bundle && state.bundle.active_project_id) || "demo_village_v1";
  }

  function loadBasemapPrefs() {
    try {
      var raw = localStorage.getItem(BASEMAP_PREFS_KEY);
      if (raw) return JSON.parse(raw) || {};
    } catch (_) {}
    return {};
  }

  function saveBasemapPrefs(patch) {
    try {
      var cur = loadBasemapPrefs();
      Object.keys(patch || {}).forEach(function (k) { cur[k] = patch[k]; });
      localStorage.setItem(BASEMAP_PREFS_KEY, JSON.stringify(cur));
    } catch (_) {}
  }

  function loadProjectBasemapNudge() {
    try {
      var raw = localStorage.getItem("wb_basemap_nudge_" + getActiveProjectIdSafe());
      if (raw) {
        var obj = JSON.parse(raw);
        return {
          dx: Number.isFinite(Number(obj && obj.dx)) ? Number(obj.dx) : 0,
          dy: Number.isFinite(Number(obj && obj.dy)) ? Number(obj.dy) : 0
        };
      }
    } catch (_) {}
    return { dx: 0, dy: 0 };
  }

  function saveProjectBasemapNudge(dx, dy) {
    try {
      localStorage.setItem("wb_basemap_nudge_" + getActiveProjectIdSafe(), JSON.stringify({
        dx: Number(dx) || 0,
        dy: Number(dy) || 0
      }));
    } catch (_) {}
  }

  function disposeBasemapSceneObjects() {
    if (gfx.basemapPlaneMesh) {
      if (gfx.scene) gfx.scene.remove(gfx.basemapPlaneMesh);
      if (gfx.basemapPlaneMesh.geometry) gfx.basemapPlaneMesh.geometry.dispose();
      if (gfx.basemapPlaneMesh.material) gfx.basemapPlaneMesh.material.dispose();
      gfx.basemapPlaneMesh = null;
    }
    if (gfx.basemapTex) {
      gfx.basemapTex.dispose();
      gfx.basemapTex = null;
    }
    gfx.basemapDemLz = null;
    gfx.basemapBaseUvs = null;
    gfx.basemapLastZExag = null;
  }

  function resetProjectBasemapState() {
    disposeBasemapSceneObjects();
    state.basemapMeta = null;
    state.basemapImageUrl = null;
    state.basemapDem = null;
    state.basemapRecommendedBounds = null;
    state.layers.basemap = false;
    var nudge = loadProjectBasemapNudge();
    state.basemapDx = nudge.dx;
    state.basemapDy = nudge.dy;
    if ($("basemap-dx")) $("basemap-dx").value = String(state.basemapDx);
    if ($("basemap-dy")) $("basemap-dy").value = String(state.basemapDy);
    updateBasemapVisuals();
    updateBasemapUIControls();
  }

  function applyBasemapUvNudge() {
    if (!gfx.basemapPlaneMesh || !gfx.basemapPlaneMesh.geometry || !gfx.basemapBaseUvs) return;
    var b = (state.basemapDem && state.basemapDem.bounds) || (state.basemapMeta && state.basemapMeta.bounds);
    if (!Array.isArray(b) || b.length !== 4) return;
    var w = Math.max(1e-6, Number(b[2]) - Number(b[0]));
    var h = Math.max(1e-6, Number(b[3]) - Number(b[1]));
    var du = -(Number(state.basemapDx) || 0) / w;
    var dv = -(Number(state.basemapDy) || 0) / h;

    var uvAttr = gfx.basemapPlaneMesh.geometry.attributes.uv;
    if (!uvAttr) return;
    var dst = uvAttr.array;
    var src = gfx.basemapBaseUvs;
    var len = src.length;
    for (var i = 0; i < len; i += 2) {
      dst[i] = src[i] + du;
      dst[i + 1] = src[i + 1] + dv;
    }
    uvAttr.needsUpdate = true;
  }

  function updateBasemapTerrainY(force) {
    if (!gfx.basemapPlaneMesh || !gfx.basemapPlaneMesh.geometry || !gfx.basemapDemLz) return;
    if (!force && gfx.basemapLastZExag === state.zExag) return;
    var geo = gfx.basemapPlaneMesh.geometry;
    var posAttr = geo.attributes.position;
    if (!posAttr || posAttr.count !== gfx.basemapDemLz.length) return;
    var lzArr = gfx.basemapDemLz;
    var zEx = state.zExag;
    for (var i = 0; i < lzArr.length; i++) {
      posAttr.setY(i, (lzArr[i] - BASEMAP_TERRAIN_Z_SINK) * zEx);
    }
    posAttr.needsUpdate = true;
    geo.computeVertexNormals();
    gfx.basemapLastZExag = zEx;
  }

  function rebuildBasemapTerrainMesh(demData) {
    if (gfx.basemapPlaneMesh) {
      if (gfx.scene) gfx.scene.remove(gfx.basemapPlaneMesh);
      if (gfx.basemapPlaneMesh.geometry) gfx.basemapPlaneMesh.geometry.dispose();
      if (gfx.basemapPlaneMesh.material) gfx.basemapPlaneMesh.material.dispose();
      gfx.basemapPlaneMesh = null;
    }
    gfx.basemapDemLz = null;
    gfx.basemapBaseUvs = null;
    gfx.basemapLastZExag = null;

    if (!gfx.scene || !gfx.basemapTex || !state.basemapMeta || !state.basemapMeta.bounds) return;

    var dem = demData || state.basemapDem;
    var b = (dem && Array.isArray(dem.bounds) && dem.bounds.length === 4) ? dem.bounds : state.basemapMeta.bounds;
    var xMin = Number(b[0]), yMin = Number(b[1]), xMax = Number(b[2]), yMax = Number(b[3]);
    var w = Math.max(1.0, xMax - xMin);
    var h = Math.max(1.0, yMax - yMin);

    var nx = 2, ny = 2;
    var hasValidDem = !!(
      dem &&
      Number(dem.nx) >= 2 &&
      Number(dem.ny) >= 2 &&
      Array.isArray(dem.lz_list) &&
      dem.lz_list.length === Number(dem.nx) * Number(dem.ny)
    );
    if (hasValidDem) {
      nx = Number(dem.nx);
      ny = Number(dem.ny);
    }

    var geo = new THREE.PlaneGeometry(w, h, nx - 1, ny - 1);
    geo.rotateX(-Math.PI / 2);

    var vCount = nx * ny;
    var lzBuf = new Float32Array(vCount);
    if (hasValidDem) {
      var originZ = state.origin ? Number(state.origin.z || 0) : 0;
      var demOriginZ = Number.isFinite(Number(dem.z_origin)) ? Number(dem.z_origin) : originZ;
      var dzOrigin = demOriginZ - originZ;
      var rawLz = dem.lz_list;
      for (var i = 0; i < vCount; i++) {
        var v = Number(rawLz[i]);
        lzBuf[i] = Number.isFinite(v) ? (v + dzOrigin) : 0;
      }
    } else {
      var fallbackLz = gfx.tinBounds ? gfx.tinBounds.zMin : -10.0;
      for (var j = 0; j < vCount; j++) lzBuf[j] = fallbackLz;
    }
    gfx.basemapDemLz = lzBuf;
    gfx.basemapBaseUvs = new Float32Array(geo.attributes.uv.array);

    var mat = new THREE.MeshLambertMaterial({
      map: gfx.basemapTex,
      color: 0xffffff,
      side: THREE.DoubleSide,
      transparent: state.basemapOpacity < 0.99,
      opacity: state.basemapOpacity,
      depthTest: true,
      depthWrite: state.basemapOpacity >= 0.95,
      polygonOffset: true,
      polygonOffsetFactor: 2,
      polygonOffsetUnits: 2
    });

    var mesh = new THREE.Mesh(geo, mat);
    mesh.renderOrder = 0;
    var ox = state.origin ? state.origin.x : 0;
    var oy = state.origin ? state.origin.y : 0;
    mesh.position.set(0.5 * (xMin + xMax) - ox, 0, -(0.5 * (yMin + yMax) - oy));
    gfx.basemapPlaneMesh = mesh;

    updateBasemapTerrainY(true);
    applyBasemapUvNudge();
    gfx.scene.add(mesh);
  }

  function updateBasemapVisuals() {
    var hasReady = !!(gfx.basemapTex && gfx.basemapPlaneMesh && state.basemapMeta && state.basemapMeta.bounds);
    var active = !!(state.layers.basemap && hasReady);

    // 卫星底图开启时：显示单层全区域连续 3D 起伏卫星真山体，并自动隐藏窄带 tinMesh 彻底消除双层重影
    // 卫星底图关闭时：无损恢复原有高程伪彩色 tinMesh（仍支持随时勾选 TIN 线框核查）
    if (gfx.tinMesh && gfx.tinMesh.material) {
      var mat = gfx.tinMesh.material;
      if (active) {
        gfx.tinMesh.visible = false;
      } else {
        gfx.tinMesh.visible = state.layers.tin;
        var needRestore = (gfx.tinBasemapMode || mat.map !== null || !mat.vertexColors);
        mat.map = null;
        mat.vertexColors = true;
        mat.color.setHex(0xffffff);
        mat.transparent = state.layers.tinAlpha;
        mat.opacity = state.layers.tinAlpha ? 0.45 : 1.0;
        mat.depthWrite = !state.layers.tinAlpha;
        mat.polygonOffset = true;
        mat.polygonOffsetFactor = 2;
        mat.polygonOffsetUnits = 2;
        if (needRestore) {
          gfx.tinBasemapMode = false;
          mat.needsUpdate = true;
        }
      }
    }
    if (gfx.tinWire) {
      gfx.tinWire.visible = state.layers.wire;
    }

    if (gfx.basemapPlaneMesh && gfx.basemapPlaneMesh.material) {
      gfx.basemapPlaneMesh.visible = active;
      if (active) {
        updateBasemapTerrainY(false);
        var pMat = gfx.basemapPlaneMesh.material;
        var nextTransparent = state.basemapOpacity < 0.99;
        var nextDepthWrite = state.basemapOpacity >= 0.95;
        var matStateChanged = (pMat.transparent !== nextTransparent || pMat.depthWrite !== nextDepthWrite);
        pMat.opacity = state.basemapOpacity;
        pMat.transparent = nextTransparent;
        pMat.depthWrite = nextDepthWrite;
        if (matStateChanged) pMat.needsUpdate = true;
      }
    }

    var attrEl = $("basemap-attribution");
    if (attrEl) {
      if (active && state.basemapMeta && state.basemapMeta.attribution) {
        var zoomTxt = state.basemapMeta.zoom ? (" · Z" + state.basemapMeta.zoom) : "";
        var demTxt = state.basemapDem ? (" · 3D真山体 " + state.basemapDem.nx + "×" + state.basemapDem.ny) : "";
        attrEl.textContent = "🛰 " + state.basemapMeta.attribution + zoomTxt + demTxt;
        attrEl.classList.remove("hidden");
      } else {
        attrEl.classList.add("hidden");
      }
    }

    var topBtn = $("btn-open-basemap");
    if (topBtn) {
      topBtn.classList.toggle("active", active);
    }
  }

  function updateBasemapUIControls() {
    var hasMeta = !!(state.basemapMeta && state.basemapMeta.bounds);
    var chk = $("lyr-basemap");
    if (chk) chk.checked = !!(state.layers.basemap && hasMeta);

    var opRow = $("basemap-opacity-row");
    var opSlider = $("basemap-opacity-slider");
    var opVal = $("basemap-opacity-val");
    if (opSlider) {
      opSlider.value = String(state.basemapOpacity);
      opSlider.disabled = !hasMeta;
    }
    if (opVal) opVal.textContent = Math.round(state.basemapOpacity * 100) + "%";
    if (opRow) opRow.classList.toggle("disabled", !hasMeta);

    var clearBtn = $("btn-basemap-clear");
    if (clearBtn) clearBtn.disabled = !hasMeta || state.basemapLoading || !BACKEND_AVAILABLE;

    renderBasemapStatusCard();
  }

  function renderBasemapStatusCard() {
    var card = $("basemap-status-card");
    if (!card) return;
    if (!BACKEND_AVAILABLE) {
      card.className = "basemap-status-card";
      card.innerHTML =
        '<div class="basemap-status-title"><span class="basemap-status-dot"></span>当前为离线/静态预览模式</div>' +
        '<div class="basemap-status-meta">请通过「启动3D水力工作台.bat」或 server.py 启动本地服务后拉取或导入高清卫星底图。</div>';
      return;
    }
    if (state.basemapMeta && state.basemapMeta.bounds) {
      var m = state.basemapMeta;
      var b = m.bounds;
      var zStr = m.zoom ? ("Z" + m.zoom + " · ") : "";
      var crsStr = m.crs_label ? (m.crs_label + " · ") : "";
      var tileStr = "";
      if (m.tile_count) {
        if (typeof m.tiles_from_cache === "number" || typeof m.tiles_downloaded === "number") {
          tileStr = "瓦片 " + m.tile_count + " 块（本地命中 " + (m.tiles_from_cache || 0) + " / 新下载 " + (m.tiles_downloaded || 0) + "） · ";
        } else {
          tileStr = m.tile_count + " 块瓦片 · ";
        }
      }
      var tileDirHtml = m.tile_dir_rel
        ? ('<br/>瓦块保存位置：' + escHtml(m.tile_dir_rel))
        : (state.basemapTileRootRel ? ('<br/>源文件夹瓦块根目录：' + escHtml(state.basemapTileRootRel)) : '');
      card.className = "basemap-status-card cached";
      card.innerHTML =
        '<div class="basemap-status-title"><span class="basemap-status-dot ok"></span>' +
        '<span>当前工程已缓存：' + escHtml(m.source_label || m.source || "卫星底图") + '</span></div>' +
        '<div class="basemap-status-meta">' +
        escHtml(zStr + crsStr + tileStr + (m.width || 0) + "×" + (m.height || 0) + " px · 中央经线 " + (m.central_meridian || 105) + "°E") +
        tileDirHtml +
        '<br/>范围 X:[' + Number(b[0]).toFixed(1) + ', ' + Number(b[2]).toFixed(1) + ']  Y:[' + Number(b[1]).toFixed(1) + ', ' + Number(b[3]).toFixed(1) + ']' +
        (m.updated_at ? ('<br/>更新于 ' + escHtml(m.updated_at)) : '') +
        '</div>';
    } else {
      var rb = state.basemapRecommendedBounds;
      var rbHtml = rb && rb.length === 4
        ? ('<br/>推荐覆盖范围 X:[' + Number(rb[0]).toFixed(1) + ', ' + Number(rb[2]).toFixed(1) + ']  Y:[' + Number(rb[1]).toFixed(1) + ', ' + Number(rb[3]).toFixed(1) + ']')
        : '';
      var rootHtml = state.basemapTileRootRel
        ? ('<br/>原始瓦块默认保存至：' + escHtml(state.basemapTileRootRel))
        : '';
      card.className = "basemap-status-card";
      card.innerHTML =
        '<div class="basemap-status-title"><span class="basemap-status-dot"></span><span>当前工程尚未缓存卫星底图</span></div>' +
        '<div class="basemap-status-meta">支持免 Key「Esri 全球高清卫星」、导入第三方「.ovmap」图源包（自动 GCJ-02 纠偏）、自定义 XYZ 与本地 GeoTIFF。' + rootHtml + rbHtml + '</div>';
    }
  }

  async function fetchBasemapDemData(demUrl) {
    var baseUrl = demUrl || "/api/basemap/dem";
    var sep = baseUrl.indexOf("?") === -1 ? "?" : "&";
    var resp = await fetch(baseUrl + sep + "_t=" + Date.now());
    if (!resp.ok) throw new Error("DEM HTTP " + resp.status);
    var data = await resp.json();
    if (!data || data.ok === false || !Array.isArray(data.lz_list)) {
      throw new Error((data && data.error) || "无效的三维高程格网数据");
    }
    return data;
  }

  function loadBasemapTexture(imageUrl, onReady, onFail, demUrl) {
    if (!imageUrl) {
      if (onFail) onFail(new Error("底图地址为空"));
      return;
    }
    var texPromise = new Promise(function (resolve, reject) {
      var loader = new THREE.TextureLoader();
      var sep = imageUrl.indexOf("?") === -1 ? "?" : "&";
      var urlWithBust = imageUrl + sep + "_t=" + Date.now();
      loader.load(
        urlWithBust,
        function (tex) {
          tex.flipY = true;
          tex.wrapS = THREE.ClampToEdgeWrapping;
          tex.wrapT = THREE.ClampToEdgeWrapping;
          tex.minFilter = THREE.LinearMipmapLinearFilter;
          tex.magFilter = THREE.LinearFilter;
          tex.generateMipmaps = true;
          if (gfx.renderer && gfx.renderer.capabilities && typeof gfx.renderer.capabilities.getMaxAnisotropy === "function") {
            tex.anisotropy = Math.min(8, gfx.renderer.capabilities.getMaxAnisotropy() || 1);
          }
          tex.needsUpdate = true;
          resolve(tex);
        },
        undefined,
        function (err) {
          reject(err || new Error("纹理加载失败"));
        }
      );
    });

    var demPromise = BACKEND_AVAILABLE
      ? fetchBasemapDemData(demUrl).catch(function (err) {
          console.warn("加载底图 3D 高程格网失败，将降级平面展示:", err);
          return null;
        })
      : Promise.resolve(null);

    Promise.all([texPromise, demPromise]).then(function (pair) {
      var tex = pair[0];
      var demData = pair[1];
      if (gfx.basemapTex) gfx.basemapTex.dispose();
      gfx.basemapTex = tex;
      state.basemapDem = demData;

      rebuildBasemapTerrainMesh(demData);
      updateBasemapVisuals();
      updateBasemapUIControls();
      if (onReady) onReady(tex, demData);
    }).catch(function (err) {
      console.error("卫星底图加载失败:", err);
      if (onFail) onFail(err || new Error("卫星底图加载失败"));
    });
  }

  async function loadBasemapStatus(autoEnableIfCached) {
    if (!BACKEND_AVAILABLE) return;
    try {
      var resp = await fetch("/api/basemap/status");
      if (!resp.ok) return;
      var data = await resp.json();
      if (!data || data.ok === false) return;

      state.basemapRecommendedBounds = data.recommended_bounds || null;
      if (data.tile_root_rel) state.basemapTileRootRel = data.tile_root_rel;
      if (data.has_basemap && data.meta && data.image_url) {
        state.basemapMeta = data.meta;
        state.basemapImageUrl = data.image_url;
        if (autoEnableIfCached) {
          state.layers.basemap = true;
        }
        loadBasemapTexture(data.image_url, function () {
          updateBasemapVisuals();
          updateBasemapUIControls();
        }, undefined, data.dem_url);
      } else {
        state.basemapMeta = null;
        state.basemapImageUrl = null;
        state.basemapDem = null;
        state.layers.basemap = false;
        disposeBasemapSceneObjects();
        updateBasemapVisuals();
        updateBasemapUIControls();
      }
    } catch (err) {
      console.warn("读取卫星底图缓存状态失败:", err);
    }
  }

  function getSelectedBasemapSource() {
    var checked = document.querySelector('input[name="basemap-source"]:checked');
    return checked ? checked.value : "esri";
  }

  function getSelectedOvmapSource() {
    if (!state.ovmapPack || !Array.isArray(state.ovmapPack.regular_sources)) return null;
    var sel = $("basemap-ovmap-select");
    if (!sel || sel.value === "") return null;
    var idx = parseInt(sel.value, 10);
    if (!Number.isFinite(idx) || idx < 0 || idx >= state.ovmapPack.regular_sources.length) return null;
    return state.ovmapPack.regular_sources[idx];
  }

  function renderOvmapSelectedDetail() {
    var det = $("basemap-ovmap-detail");
    if (!det) return;
    var src = getSelectedOvmapSource();
    if (!src) {
      det.textContent = "当前过滤条件下无匹配图源，请清空筛选词后重选。";
      return;
    }
    var crsBadge = (Number(src.crs_type) === 1) ? "GCJ-02 自动纠偏（火星坐标→CGCS2000）" : "WGS84（直投 CGCS2000）";
    var tileDesc = (Number(src.tile_size) === 512)
      ? (src.is_512_quadrant ? "512px（大字版 · 父瓦片去重象限裁剪）" : "512px（高清缩放对齐）")
      : "256px 标准瓦片";
    var portHint = (src.port && src.port !== 80 && src.port !== 443) ? (":" + src.port) : "";
    det.textContent =
      "坐标系：" + crsBadge +
      " ｜ 有效层级：Z" + (src.min_zoom || 1) + "~Z" + (src.max_zoom || 18) +
      " ｜ 瓦片：" + tileDesc +
      " ｜ 协议：" + String(src.scheme || "http").toUpperCase() + portHint +
      (src.group ? (" ｜ 分组：" + src.group) : "");
  }

  function renderOvmapPackUI(preserveSelection) {
    var summaryEl = $("basemap-ovmap-summary");
    var pickerEl = $("basemap-ovmap-picker");
    var selectEl = $("basemap-ovmap-select");
    var clearBtn = $("btn-basemap-ovmap-clear");
    var skippedBox = $("basemap-ovmap-skipped-box");
    var skippedSummary = $("basemap-ovmap-skipped-summary");
    var skippedList = $("basemap-ovmap-skipped-list");

    var pack = state.ovmapPack;
    if (!pack || !Array.isArray(pack.regular_sources)) {
      if (summaryEl) {
        summaryEl.className = "basemap-ovmap-summary";
        summaryEl.textContent = "尚未导入 .ovmap 文件，请点击右上角「导入 .ovmap 文件」。";
      }
      if (pickerEl) pickerEl.classList.add("hidden");
      if (clearBtn) clearBtn.disabled = true;
      if (skippedBox) skippedBox.classList.add("hidden");
      return;
    }

    var regs = pack.regular_sources || [];
    var skips = pack.skipped_sources || [];
    if (summaryEl) {
      summaryEl.className = "basemap-ovmap-summary loaded";
      summaryEl.textContent =
        "已导入 " + (pack.filename || "自定义.ovmap") + "：" +
        regs.length + " 条可用" +
        (skips.length ? (" / 已跳过 " + skips.length + " 条 geauth 历史影像") : "");
    }
    if (pickerEl) pickerEl.classList.remove("hidden");
    if (clearBtn) clearBtn.disabled = false;

    if (skippedBox && skippedSummary && skippedList) {
      if (skips.length > 0) {
        skippedBox.classList.remove("hidden");
        skippedSummary.textContent = "已按合规规范跳过 " + skips.length + " 条私有协议图源（点击查看明细）";
        skippedList.innerHTML = skips.map(function (s) {
          return "<li><strong>" + escHtml(s.name || ("#" + s.map_id)) + "</strong>（" +
            escHtml(s.protocol_hex || "0x00030000") + "）：" +
            escHtml(s.reason || "Google Earth geauth 历史影像私有协议，非标准 XYZ，已跳过") + "</li>";
        }).join("");
      } else {
        skippedBox.classList.add("hidden");
        skippedList.innerHTML = "";
      }
    }

    if (!selectEl) return;
    var prevIdx = preserveSelection ? selectEl.value : "";
    var kw = (($("basemap-ovmap-filter") && $("basemap-ovmap-filter").value) || "").trim().toLowerCase();
    var prefs = loadBasemapPrefs();
    var savedMapId = prefs.ovmap_map_id;

    selectEl.innerHTML = "";
    var matchedIndices = [];
    for (var i = 0; i < regs.length; i++) {
      var s = regs[i];
      var crsTag = (Number(s.crs_type) === 1) ? "GCJ-02 自动纠偏" : "WGS84";
      var hay = [s.name || "", s.group || "", crsTag, "z" + (s.max_zoom || ""), (s.tile_size || 256) + "px", String(s.map_id || "")].join(" ").toLowerCase();
      if (kw && hay.indexOf(kw) === -1) continue;
      matchedIndices.push(i);
      var opt = document.createElement("option");
      opt.value = String(i);
      var sizeTag = (Number(s.tile_size) === 512) ? (s.is_512_quadrant ? "512px象限" : "512px") : "256px";
      opt.textContent =
        "[" + crsTag + "] " + (s.name || ("图源#" + s.map_id)) +
        " (MaxZ " + (s.max_zoom || 18) + " · " + sizeTag +
        (s.group ? (" · " + s.group) : "") + ")";
      selectEl.appendChild(opt);
    }

    if (matchedIndices.length > 0) {
      if (prevIdx !== "" && matchedIndices.indexOf(parseInt(prevIdx, 10)) !== -1) {
        selectEl.value = prevIdx;
      } else if (savedMapId !== undefined && savedMapId !== null) {
        var foundIdx = matchedIndices.find(function (idx) {
          return String(regs[idx].map_id) === String(savedMapId);
        });
        selectEl.value = String(foundIdx !== undefined ? foundIdx : matchedIndices[0]);
      } else {
        selectEl.value = String(matchedIndices[0]);
      }
    }
    renderOvmapSelectedDetail();
  }

  async function handleOvmapFileImport(file) {
    if (!file) return;
    if (!BACKEND_AVAILABLE) {
      showToast("请先启动本地工作台后端服务（server.py）再导入 .ovmap 文件。", "warn");
      return;
    }
    if (file.size > 16 * 1024 * 1024) {
      setBasemapModalMsg("所选 .ovmap 文件超过 16 MB 上限，请检查文件是否正确。", "err");
      return;
    }
    try {
      setBasemapModalMsg("正在解析 .ovmap 自定义图源包，请稍候...", "loading");
      var b64 = await fileToBase64(file);
      var resp = await fetch("/api/basemap/ovmap/parse", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ filename: file.name, content_base64: b64 })
      });
      var data = await resp.json();
      if (!resp.ok || !data || data.ok === false) {
        throw new Error((data && (data.error || data.detail)) || ("解析失败 (HTTP " + resp.status + ")"));
      }
      state.ovmapPack = {
        filename: data.filename || file.name,
        total_count: data.total_count || 0,
        regular_count: data.regular_count || 0,
        skipped_count: data.skipped_count || 0,
        regular_sources: data.regular_sources || [],
        skipped_sources: data.skipped_sources || []
      };
      saveOvmapPackToStorage(state.ovmapPack);
      if ($("basemap-ovmap-filter")) $("basemap-ovmap-filter").value = "";
      renderOvmapPackUI(false);
      var msg =
        "已导入 " + state.ovmapPack.filename + "：" +
        state.ovmapPack.regular_count + " 条可用图源" +
        (state.ovmapPack.skipped_count ? ("，已按规范跳过 " + state.ovmapPack.skipped_count + " 条 geauth 历史影像") : "") +
        "（仅保存于本机浏览器）。";
      setBasemapModalMsg(msg, "ok");
      showToast(msg, "success");
    } catch (err) {
      var errMsg = (err && err.message) ? err.message : String(err);
      setBasemapModalMsg(".ovmap 解析失败：" + errMsg, "err");
      showToast(".ovmap 解析失败：" + errMsg, "error");
    }
  }

  function syncBasemapSourcePanels() {
    var src = getSelectedBasemapSource();
    document.querySelectorAll("#basemap-source-grid .basemap-src-card").forEach(function (card) {
      card.classList.toggle("active", card.dataset.src === src);
    });
    var isOnline = (src !== "geotiff");
    if ($("basemap-online-section")) $("basemap-online-section").classList.toggle("hidden", !isOnline);
    if ($("basemap-ovmap-section")) $("basemap-ovmap-section").classList.toggle("hidden", src !== "ovmap");
    if ($("basemap-xyz-section")) $("basemap-xyz-section").classList.toggle("hidden", src !== "custom_xyz");
    if ($("basemap-geotiff-section")) $("basemap-geotiff-section").classList.toggle("hidden", src !== "geotiff");

    var fetchBtn = $("btn-basemap-fetch");
    if (fetchBtn && !state.basemapLoading) {
      fetchBtn.textContent = (src === "geotiff") ? "导入并加载本地影像" : "拉取并加载卫星底图";
    }
    saveBasemapPrefs({ source: src });
  }

  function setBasemapModalMsg(text, kind) {
    var el = $("basemap-modal-msg");
    if (!el) return;
    if (!text) {
      el.textContent = "";
      el.className = "basemap-msg-box hidden";
      return;
    }
    el.textContent = text;
    el.className = "basemap-msg-box" + (kind ? (" " + kind) : "");
  }

  function openBasemapModal() {
    var modal = $("modal-basemap");
    if (!modal) return;
    setBasemapModalMsg("", "");
    renderBasemapStatusCard();
    syncBasemapSourcePanels();
    if ($("basemap-dx")) $("basemap-dx").value = String(state.basemapDx || 0);
    if ($("basemap-dy")) $("basemap-dy").value = String(state.basemapDy || 0);
    modal.classList.remove("hidden");
    if (BACKEND_AVAILABLE) {
      // 刷新状态卡（不强行改变当前开关状态）
      fetch("/api/basemap/status").then(function (r) { return r.json(); }).then(function (d) {
        if (d && d.ok) {
          state.basemapRecommendedBounds = d.recommended_bounds || state.basemapRecommendedBounds;
          if (d.tile_root_rel) state.basemapTileRootRel = d.tile_root_rel;
          if (d.has_basemap && d.meta) state.basemapMeta = d.meta;
          renderBasemapStatusCard();
        }
      }).catch(function () {});
    }
  }

  function closeBasemapModal() {
    var modal = $("modal-basemap");
    if (modal) modal.classList.add("hidden");
  }

  function applyBasemapNudge(dx, dy) {
    state.basemapDx = Number.isFinite(Number(dx)) ? Number(dx) : 0;
    state.basemapDy = Number.isFinite(Number(dy)) ? Number(dy) : 0;
    saveProjectBasemapNudge(state.basemapDx, state.basemapDy);
    applyBasemapUvNudge();
  }

  async function handleBasemapFetchOrUpload() {
    if (!BACKEND_AVAILABLE) {
      showToast("请先启动本地工作台后端服务（server.py）再加载卫星底图。", "warn");
      return;
    }
    if (state.basemapLoading) return;

    var src = getSelectedBasemapSource();
    var cmVal = parseFloat(($("basemap-cm") && $("basemap-cm").value) || "105");
    if (!Number.isFinite(cmVal)) cmVal = 105.0;
    saveBasemapPrefs({ cm: cmVal });

    var fetchBtn = $("btn-basemap-fetch");
    var clearBtn = $("btn-basemap-clear");
    state.basemapLoading = true;
    if (fetchBtn) {
      fetchBtn.disabled = true;
      fetchBtn.textContent = (src === "geotiff") ? "正在解析并导入本地影像..." : "正在并发拉取并重采样瓦片...";
    }
    if (clearBtn) clearBtn.disabled = true;

    try {
      var resp, data;
      if (src === "geotiff") {
        var imgFileInput = $("basemap-geotiff-file");
        var wfFileInput = $("basemap-worldfile-file");
        var file = imgFileInput && imgFileInput.files && imgFileInput.files[0];
        if (!file) {
          throw new Error("请先选择要导入的本地影像文件（.tif / .tiff / .jpg / .png）。");
        }
        if (file.size > 64 * 1024 * 1024) {
          throw new Error("所选影像文件超过 64 MB 上限，请先裁剪或适当降采样后重试。");
        }
        setBasemapModalMsg("正在读取本地影像并解析地理配准坐标，请稍候...", "loading");
        var imgB64 = await fileToBase64(file);
        var wfText = null;
        if (wfFileInput && wfFileInput.files && wfFileInput.files[0]) {
          wfText = await wfFileInput.files[0].text();
        }
        var manualBounds = null;
        var mx0 = $("basemap-manual-xmin") && $("basemap-manual-xmin").value.trim();
        var my0 = $("basemap-manual-ymin") && $("basemap-manual-ymin").value.trim();
        var mx1 = $("basemap-manual-xmax") && $("basemap-manual-xmax").value.trim();
        var my1 = $("basemap-manual-ymax") && $("basemap-manual-ymax").value.trim();
        if (mx0 || my0 || mx1 || my1) {
          var arrB = [parseFloat(mx0), parseFloat(my0), parseFloat(mx1), parseFloat(my1)];
          if (!arrB.every(Number.isFinite)) {
            throw new Error("手动四角坐标需完整填写 4 个有效数字，或全部留空自动读取。");
          }
          manualBounds = arrB;
        }
        resp = await fetch("/api/basemap/upload", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            filename: file.name,
            image_base64: imgB64,
            worldfile_text: wfText,
            bounds: manualBounds,
            central_meridian: cmVal
          })
        });
      } else {
        var zoomVal = ($("basemap-zoom") && $("basemap-zoom").value) || "auto";
        var customUrl = ($("basemap-custom-url") && $("basemap-custom-url").value.trim()) || "";
        var xyzGcj02 = !!($("basemap-xyz-gcj02") && $("basemap-xyz-gcj02").checked);
        var ovmapSource = (src === "ovmap") ? getSelectedOvmapSource() : null;

        saveBasemapPrefs({
          zoom: zoomVal,
          custom_url: customUrl,
          xyz_gcj02: xyzGcj02,
          ovmap_map_id: ovmapSource ? ovmapSource.map_id : undefined
        });

        if (src === "ovmap" && !ovmapSource) {
          throw new Error("请先导入 .ovmap 文件并选择一条可用图源。");
        }
        if (src === "custom_xyz" && !customUrl) {
          throw new Error("请先填写自定义 XYZ 瓦片 URL 模板。");
        }

        var loadHint = (src === "ovmap" && ovmapSource)
          ? ("正在加载【" + (ovmapSource.name || "第三方图源") + "】（优先命中本地瓦块，未命中将并发下载并执行正射重采样）...")
          : "正在并发拉取高清瓦片（优先命中本地瓦块）并执行 CGCS2000 正射双线性重采样，请稍候...";
        setBasemapModalMsg(loadHint, "loading");

        var reqBody = {
          source: src,
          zoom: zoomVal,
          central_meridian: cmVal
        };
        if (src === "ovmap") {
          reqBody.ovmap_source = ovmapSource;
        } else if (src === "custom_xyz") {
          reqBody.custom_url = customUrl;
          reqBody.gcj02 = xyzGcj02;
        }

        resp = await fetch("/api/basemap/fetch", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(reqBody)
        });
      }

      data = await resp.json();
      if (!resp.ok || !data || data.ok === false) {
        throw new Error((data && (data.error || data.detail)) || ("请求失败 (HTTP " + resp.status + ")"));
      }

      state.basemapMeta = data.meta;
      state.basemapImageUrl = data.image_url;
      state.layers.basemap = true;

      await new Promise(function (resolve, reject) {
        loadBasemapTexture(data.image_url, resolve, reject, data.dem_url);
      });

      var okMsg = data.message || "卫星底图已加载完成并贴合至三维地形与 2D 视图！";
      setBasemapModalMsg(okMsg, "ok");
      showToast(okMsg, "success");
    } catch (err) {
      var errMsg = (err && err.message) ? err.message : String(err);
      setBasemapModalMsg("加载失败：" + errMsg, "err");
      showToast("卫星底图加载失败：" + errMsg, "error");
    } finally {
      state.basemapLoading = false;
      if (fetchBtn) {
        fetchBtn.disabled = false;
        fetchBtn.textContent = (getSelectedBasemapSource() === "geotiff") ? "导入并加载本地影像" : "拉取并加载卫星底图";
      }
      updateBasemapUIControls();
    }
  }

  async function handleBasemapClear() {
    if (!BACKEND_AVAILABLE || state.basemapLoading) return;
    var clearTiles = !!($("basemap-clear-tiles-chk") && $("basemap-clear-tiles-chk").checked);
    try {
      var resp = await fetch("/api/basemap/clear", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ clear_tiles: clearTiles })
      });
      var data = await resp.json();
      if (!resp.ok || (data && data.ok === false)) {
        throw new Error((data && data.error) || ("HTTP " + resp.status));
      }
      disposeBasemapSceneObjects();
      state.basemapMeta = null;
      state.basemapImageUrl = null;
      state.basemapDem = null;
      state.layers.basemap = false;
      if ($("basemap-clear-tiles-chk")) $("basemap-clear-tiles-chk").checked = false;
      updateBasemapVisuals();
      updateBasemapUIControls();
      var clearMsg = (data && data.message) || "已清除当前工程的合成底图缓存（源文件夹原始瓦块已保留）。";
      setBasemapModalMsg(clearMsg, "ok");
      showToast(clearMsg, "success");
    } catch (err) {
      setBasemapModalMsg("清除缓存失败：" + err.message, "err");
      showToast("清除底图缓存失败：" + err.message, "error");
    }
  }

  function bindBasemapUIEvents() {
    // 1) 从 localStorage 恢复偏好与本地导入的 .ovmap 图源包（绝不落盘到服务端）
    var prefs = loadBasemapPrefs();
    if (Number.isFinite(Number(prefs.opacity_dem))) {
      state.basemapOpacity = Math.max(0.15, Math.min(1.0, Number(prefs.opacity_dem)));
    } else {
      state.basemapOpacity = 1.0;
    }
    var nudge = loadProjectBasemapNudge();
    state.basemapDx = nudge.dx;
    state.basemapDy = nudge.dy;

    state.ovmapPack = loadOvmapPackFromStorage();
    renderOvmapPackUI(false);

    if (prefs.source) {
      var rEl = document.querySelector('input[name="basemap-source"][value="' + prefs.source + '"]');
      if (rEl) rEl.checked = true;
    }
    if (prefs.zoom && $("basemap-zoom")) $("basemap-zoom").value = String(prefs.zoom);
    if (prefs.cm !== undefined && $("basemap-cm")) $("basemap-cm").value = String(prefs.cm);
    if (prefs.custom_url && $("basemap-custom-url")) $("basemap-custom-url").value = String(prefs.custom_url);
    if (prefs.xyz_gcj02 !== undefined && $("basemap-xyz-gcj02")) $("basemap-xyz-gcj02").checked = !!prefs.xyz_gcj02;
    if ($("basemap-dx")) $("basemap-dx").value = String(state.basemapDx);
    if ($("basemap-dy")) $("basemap-dy").value = String(state.basemapDy);

    syncBasemapSourcePanels();
    updateBasemapUIControls();

    // 2) 图层开关与透明度滑块
    var chkBasemap = $("lyr-basemap");
    if (chkBasemap) {
      chkBasemap.addEventListener("change", function (ev) {
        var wantOn = !!ev.target.checked;
        if (wantOn && !(gfx.basemapTex && state.basemapMeta)) {
          ev.target.checked = false;
          state.layers.basemap = false;
          openBasemapModal();
          showToast("当前工程尚未缓存卫星底图，请先点击「拉取并加载卫星底图」", "info");
          return;
        }
        state.layers.basemap = wantOn;
        updateBasemapVisuals();
      });
    }

    var opSlider = $("basemap-opacity-slider");
    if (opSlider) {
      opSlider.addEventListener("input", function (ev) {
        var v = parseFloat(ev.target.value);
        if (!Number.isFinite(v)) v = 1.0;
        state.basemapOpacity = Math.max(0.15, Math.min(1.0, v));
        if ($("basemap-opacity-val")) $("basemap-opacity-val").textContent = Math.round(state.basemapOpacity * 100) + "%";
        saveBasemapPrefs({ opacity_dem: state.basemapOpacity });
        updateBasemapVisuals();
      });
    }

    // 3) 打开/关闭配置弹窗
    if ($("btn-basemap-config")) $("btn-basemap-config").addEventListener("click", openBasemapModal);
    if ($("btn-open-basemap")) $("btn-open-basemap").addEventListener("click", openBasemapModal);
    if ($("btn-close-basemap-modal")) $("btn-close-basemap-modal").addEventListener("click", closeBasemapModal);
    if ($("btn-basemap-cancel")) $("btn-basemap-cancel").addEventListener("click", closeBasemapModal);
    if ($("modal-basemap")) {
      $("modal-basemap").addEventListener("click", function (ev) {
        if (ev.target === $("modal-basemap")) closeBasemapModal();
      });
    }

    // 4) 图源切换与第三方 .ovmap 导入/过滤/选择/清空
    document.querySelectorAll('input[name="basemap-source"]').forEach(function (radio) {
      radio.addEventListener("change", syncBasemapSourcePanels);
    });
    if ($("btn-basemap-ovmap-import") && $("basemap-ovmap-file")) {
      $("btn-basemap-ovmap-import").addEventListener("click", function () {
        $("basemap-ovmap-file").value = "";
        $("basemap-ovmap-file").click();
      });
      $("basemap-ovmap-file").addEventListener("change", function (ev) {
        var file = ev.target && ev.target.files && ev.target.files[0];
        if (file) handleOvmapFileImport(file);
      });
    }
    if ($("btn-basemap-ovmap-clear")) {
      $("btn-basemap-ovmap-clear").addEventListener("click", function () {
        state.ovmapPack = null;
        saveOvmapPackToStorage(null);
        if ($("basemap-ovmap-filter")) $("basemap-ovmap-filter").value = "";
        renderOvmapPackUI(false);
        setBasemapModalMsg("已清空本机浏览器中保存的 .ovmap 图源列表。", "ok");
        showToast("已清空 .ovmap 导入记录", "info");
      });
    }
    if ($("basemap-ovmap-filter")) {
      $("basemap-ovmap-filter").addEventListener("input", function () {
        renderOvmapPackUI(true);
      });
    }
    if ($("basemap-ovmap-select")) {
      $("basemap-ovmap-select").addEventListener("change", function () {
        var s = getSelectedOvmapSource();
        if (s) saveBasemapPrefs({ ovmap_map_id: s.map_id });
        renderOvmapSelectedDetail();
      });
    }

    // 5) ΔX / ΔY 实时坐标微调（无需重下瓦片）
    function onNudgeInput() {
      var dx = parseFloat(($("basemap-dx") && $("basemap-dx").value) || "0");
      var dy = parseFloat(($("basemap-dy") && $("basemap-dy").value) || "0");
      applyBasemapNudge(Number.isFinite(dx) ? dx : 0, Number.isFinite(dy) ? dy : 0);
    }
    if ($("basemap-dx")) $("basemap-dx").addEventListener("input", onNudgeInput);
    if ($("basemap-dy")) $("basemap-dy").addEventListener("input", onNudgeInput);
    if ($("btn-basemap-reset-nudge")) {
      $("btn-basemap-reset-nudge").addEventListener("click", function () {
        if ($("basemap-dx")) $("basemap-dx").value = "0";
        if ($("basemap-dy")) $("basemap-dy").value = "0";
        applyBasemapNudge(0, 0);
        showToast("底图坐标偏移已归零（ΔX=0, ΔY=0）", "info");
      });
    }

    // 6) 拉取/导入与清除按钮
    if ($("btn-basemap-fetch")) $("btn-basemap-fetch").addEventListener("click", handleBasemapFetchOrUpload);
    if ($("btn-basemap-clear")) $("btn-basemap-clear").addEventListener("click", handleBasemapClear);
  }

  // 启动工作台
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", initApp);
  } else {
    initApp();
  }
})();
