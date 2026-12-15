"""供水管网 3D 水力工作台 v1.7 — 高清卫星底图 & 第三方 .ovmap 自定义地图引擎（零 GDAL / pyproj 依赖）。

核心能力：
1. 精确 CGCS2000 高斯-克吕格（Gauss-Kruger）正反算投影（闭环误差 < 1e-4 m），
   自动兼容带带号坐标并优先尊重用户指定的中央经线，与标准 Web 墨卡托（EPSG:3857）无缝互转；
   内置高精度向量化 WGS84 → GCJ-02 火星坐标纠偏，高德/腾讯/国内谷歌图源与 CGCS2000 管网亚米级重合。
2. 支持 4 种影像图源通道：
   - esri：Esri 全球高清卫星影像（免 Key · 默认）
   - ovmap：第三方自定义地图（解析 .ovmap 二进制包，支持全占位符模板、512px 象限裁剪去重、自动识别 GCJ-02，
     合规跳过 Google Earth geauth 0x00030000 私有协议）
   - custom_xyz：自定义 XYZ/TMS 瓦片模板（支持 {z}/{x}/{y}/{-y}/{s} 与可选 GCJ-02 纠偏）
   - geotiff：本地地理配准影像导入（解析 GeoTIFF 33550/33922/34264 标签或 6 行世界文件或手填四角范围）
3. 源文件夹原始瓦块持久化：下载的原始瓦片默认保存至当前工程源目录 `basemap_tiles/<safe_source_slug>/z{z}/`，
   二次加载优先命中本地瓦块（零网络请求秒开），且目录名与缓存元数据绝不落盘任何第三方密钥或含密钥 URL。
4. 向量化正射双线性插值重采样：将 Web 墨卡托拼接大图逐像素反算至工程 CGCS2000 矩形范围，
   输出严格正北朝上（第 0 行 = y_max 北边，末行 = y_min 南边）、零旋转/尺度畸变的 basemap.jpg。
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import math
import os
import re
import shutil
import struct
import threading
import urllib.error
import urllib.parse
import urllib.request
import zlib
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

import numpy as np
from PIL import Image

# 允许处理较大无人机正射影像（仍防止异常恶意解压炸弹）
Image.MAX_IMAGE_PIXELS = 250_000_000

# =============================================================================
# 1. CGCS2000 椭球与 Web 墨卡托常量
# =============================================================================
CGCS2000_A = 6378137.0
CGCS2000_F = 1.0 / 298.257222101
CGCS2000_E2 = 2.0 * CGCS2000_F - CGCS2000_F * CGCS2000_F
CGCS2000_EP2 = CGCS2000_E2 / (1.0 - CGCS2000_E2)

# 子午线弧长展开系数（精确到 8 阶，闭环精度 < 1e-6 m）
_E2 = CGCS2000_E2
_E4 = _E2 * _E2
_E6 = _E4 * _E2
_E8 = _E4 * _E4
_M_A0 = 1.0 - _E2 / 4.0 - 3.0 * _E4 / 64.0 - 5.0 * _E6 / 256.0 - 175.0 * _E8 / 16384.0
_M_A2 = (3.0 / 8.0) * (_E2 + _E4 / 4.0 + 15.0 * _E6 / 128.0 + 35.0 * _E8 / 512.0)
_M_A4 = (15.0 / 256.0) * (_E4 + 3.0 * _E6 / 4.0 + 35.0 * _E8 / 64.0)
_M_A6 = (35.0 / 3072.0) * (_E6 + 5.0 * _E8 / 4.0)
_M_A8 = (315.0 / 131072.0) * _E8

MERCATOR_R = 6378137.0
MERCATOR_ORIGIN_SHIFT = math.pi * MERCATOR_R  # 20037508.342789244
MERCATOR_MAX_LAT = 85.0511287798066

TILE_SIZE = 256
MAX_TILES_HARD_LIMIT = 400
AUTO_ZOOM_MIN_TILES = 24
AUTO_ZOOM_MAX_TILES = 260
DEFAULT_TIMEOUT_SEC = 8.0
DEFAULT_MAX_WORKERS = 6
DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36 WaterWorkbench/1.7"
)

OVMAP_MAGIC = b"OviOA\n\x00\x00"
OVMAP_PROTO_HTTP = 0x00000000
OVMAP_PROTO_HTTPS = 0x00010000
OVMAP_PROTO_GEAUTH = 0x00030000

_GCJ_A = 6378245.0
_GCJ_EE = 0.00669342162296594323

SOURCE_META: Dict[str, Dict[str, str]] = {
    "esri": {
        "label": "Esri 全球高清卫星影像",
        "attribution": "© Esri, Maxar, Earthstar Geographics",
    },
    "ovmap": {
        "label": "第三方自定义地图 (.ovmap)",
        "attribution": "第三方自定义地图 (.ovmap)",
    },
    "custom_xyz": {
        "label": "自定义在线瓦片影像",
        "attribution": "自定义在线瓦片影像",
    },
    "geotiff": {
        "label": "本地地理配准影像 (GeoTIFF)",
        "attribution": "本地地理配准影像 (GeoTIFF)",
    },
}


# =============================================================================
# 2. 精确 CGCS2000 高斯-克吕格正反算 & Web 墨卡托转换（标量/向量通用）
# =============================================================================
def _meridian_arc(phi_rad: Union[float, np.ndarray]) -> Union[float, np.ndarray]:
    """计算赤道至大地纬度 phi_rad 的子午线弧长 X(phi)（米）。"""
    return CGCS2000_A * (
        _M_A0 * phi_rad
        - _M_A2 * np.sin(2.0 * phi_rad)
        + _M_A4 * np.sin(4.0 * phi_rad)
        - _M_A6 * np.sin(6.0 * phi_rad)
        + _M_A8 * np.sin(8.0 * phi_rad)
    )


def _meridian_arc_deriv(phi_rad: Union[float, np.ndarray]) -> Union[float, np.ndarray]:
    """子午线弧长对纬度的一阶导数 dX/dphi。"""
    return CGCS2000_A * (
        _M_A0
        - 2.0 * _M_A2 * np.cos(2.0 * phi_rad)
        + 4.0 * _M_A4 * np.cos(4.0 * phi_rad)
        - 6.0 * _M_A6 * np.cos(6.0 * phi_rad)
        + 8.0 * _M_A8 * np.cos(8.0 * phi_rad)
    )


def _strip_zone_easting(
    east_arr: np.ndarray,
    central_meridian_deg: Optional[float],
) -> Tuple[np.ndarray, float]:
    """若东坐标 >= 1e6，自动剥离前两位带号；优先尊重用户显式指定的中央经线。"""
    has_zone = east_arr >= 1_000_000.0
    inferred_cm: Optional[float] = None
    if np.any(has_zone):
        zones = np.floor(east_arr / 1_000_000.0)
        stripped = np.where(has_zone, east_arr - zones * 1_000_000.0, east_arr)
        first_zone = int(zones[has_zone].flat[0])
        if 24 <= first_zone <= 46:
            inferred_cm = float(first_zone * 3.0)
        elif 13 <= first_zone <= 23:
            inferred_cm = float(first_zone * 6.0 - 3.0)
    else:
        stripped = east_arr

    if central_meridian_deg is not None:
        cm = float(central_meridian_deg)
    elif inferred_cm is not None:
        cm = inferred_cm
    else:
        cm = 105.0
    return stripped, cm


def gk_to_latlon(
    east_m: Union[float, np.ndarray],
    north_m: Union[float, np.ndarray],
    central_meridian_deg: Optional[float] = 105.0,
    false_easting: float = 500000.0,
) -> Tuple[Union[float, np.ndarray], Union[float, np.ndarray]]:
    """CGCS2000 高斯-克吕格平面坐标 (east_m, north_m) 反算为大地经纬度 (lat_deg, lon_deg)。

    - 自动兼容带带号坐标（若 east_m >= 1e6 自动剥离前两位带号，优先尊重显式传入的 central_meridian_deg）。
    - 同时支持 Python 标量与任意形状 NumPy 数组。
    """
    is_scalar = np.isscalar(east_m) and np.isscalar(north_m)
    e_arr = np.asarray(east_m, dtype=np.float64)
    n_arr = np.asarray(north_m, dtype=np.float64)
    e_stripped, cm_deg = _strip_zone_easting(e_arr, central_meridian_deg)

    y = e_stripped - float(false_easting)
    x = n_arr

    # 迭代求底点纬度 phi_f（4 次牛顿迭代即达机器精度 < 1e-15 rad）
    phi_f = x / (CGCS2000_A * _M_A0)
    for _ in range(5):
        f_val = _meridian_arc(phi_f) - x
        df_val = _meridian_arc_deriv(phi_f)
        phi_f = phi_f - f_val / df_val

    sin_f = np.sin(phi_f)
    cos_f = np.cos(phi_f)
    tan_f = np.tan(phi_f)
    t2 = tan_f * tan_f
    t4 = t2 * t2
    t6 = t4 * t2
    eta2 = CGCS2000_EP2 * cos_f * cos_f
    eta4 = eta2 * eta2

    denom = np.sqrt(1.0 - CGCS2000_E2 * sin_f * sin_f)
    nf = CGCS2000_A / denom
    mf = CGCS2000_A * (1.0 - CGCS2000_E2) / (denom * denom * denom)

    d = y / nf
    d2 = d * d
    d3 = d2 * d
    d4 = d2 * d2
    d5 = d4 * d
    d6 = d4 * d2
    d7 = d6 * d

    lat_rad = phi_f - (nf * tan_f / mf) * (
        d2 / 2.0
        - (d4 / 24.0) * (5.0 + 3.0 * t2 + eta2 - 9.0 * t2 * eta2 - 4.0 * eta4)
        + (d6 / 720.0) * (61.0 + 90.0 * t2 + 45.0 * t4 + 46.0 * eta2 - 252.0 * t2 * eta2 - 90.0 * t4 * eta2)
    )
    lon_rad = math.radians(cm_deg) + (
        d
        - (d3 / 6.0) * (1.0 + 2.0 * t2 + eta2)
        + (d5 / 120.0) * (5.0 + 28.0 * t2 + 24.0 * t4 + 6.0 * eta2 + 8.0 * t2 * eta2)
        - (d7 / 5040.0) * (61.0 + 662.0 * t2 + 1320.0 * t4 + 720.0 * t6)
    ) / cos_f

    lat_deg = np.degrees(lat_rad)
    lon_deg = np.degrees(lon_rad)
    if is_scalar:
        return float(lat_deg), float(lon_deg)
    return lat_deg, lon_deg


def latlon_to_gk(
    lat_deg: Union[float, np.ndarray],
    lon_deg: Union[float, np.ndarray],
    central_meridian_deg: float = 105.0,
    false_easting: float = 500000.0,
) -> Tuple[Union[float, np.ndarray], Union[float, np.ndarray]]:
    """大地经纬度 (lat_deg, lon_deg) 正算为 CGCS2000 高斯-克吕格平面坐标 (east_m, north_m)。"""
    is_scalar = np.isscalar(lat_deg) and np.isscalar(lon_deg)
    phi = np.radians(np.asarray(lat_deg, dtype=np.float64))
    lam = np.radians(np.asarray(lon_deg, dtype=np.float64))
    lam0 = math.radians(float(central_meridian_deg))
    dl = lam - lam0

    sin_p = np.sin(phi)
    cos_p = np.cos(phi)
    tan_p = np.tan(phi)
    t2 = tan_p * tan_p
    t4 = t2 * t2
    eta2 = CGCS2000_EP2 * cos_p * cos_p
    eta4 = eta2 * eta2

    n_rad = CGCS2000_A / np.sqrt(1.0 - CGCS2000_E2 * sin_p * sin_p)
    x_arc = _meridian_arc(phi)

    lc = dl * cos_p
    lc2 = lc * lc
    lc3 = lc2 * lc
    lc4 = lc2 * lc2
    lc5 = lc4 * lc
    lc6 = lc4 * lc2

    north = x_arc + n_rad * tan_p * (
        lc2 / 2.0
        + (lc4 / 24.0) * (5.0 - t2 + 9.0 * eta2 + 4.0 * eta4)
        + (lc6 / 720.0) * (61.0 - 58.0 * t2 + t4 + 270.0 * eta2 - 330.0 * t2 * eta2)
    )
    east = float(false_easting) + n_rad * (
        lc
        + (lc3 / 6.0) * (1.0 - t2 + eta2)
        + (lc5 / 120.0) * (5.0 - 18.0 * t2 + t4 + 14.0 * eta2 - 58.0 * t2 * eta2)
    )
    if is_scalar:
        return float(east), float(north)
    return east, north


def latlon_to_mercator(
    lat_deg: Union[float, np.ndarray],
    lon_deg: Union[float, np.ndarray],
) -> Tuple[Union[float, np.ndarray], Union[float, np.ndarray]]:
    """经纬度 (lat_deg, lon_deg) 转标准 Web 墨卡托 EPSG:3857 (mx, my)。"""
    is_scalar = np.isscalar(lat_deg) and np.isscalar(lon_deg)
    lat_c = np.clip(np.asarray(lat_deg, dtype=np.float64), -MERCATOR_MAX_LAT, MERCATOR_MAX_LAT)
    lon_c = np.asarray(lon_deg, dtype=np.float64)
    mx = lon_c * (MERCATOR_ORIGIN_SHIFT / 180.0)
    my = MERCATOR_R * np.log(np.tan(math.pi / 4.0 + np.radians(lat_c) / 2.0))
    if is_scalar:
        return float(mx), float(my)
    return mx, my


def mercator_to_latlon(
    mx: Union[float, np.ndarray],
    my: Union[float, np.ndarray],
) -> Tuple[Union[float, np.ndarray], Union[float, np.ndarray]]:
    """标准 Web 墨卡托 EPSG:3857 (mx, my) 转经纬度 (lat_deg, lon_deg)。"""
    is_scalar = np.isscalar(mx) and np.isscalar(my)
    mx_arr = np.asarray(mx, dtype=np.float64)
    my_arr = np.asarray(my, dtype=np.float64)
    lon_deg = (mx_arr / MERCATOR_ORIGIN_SHIFT) * 180.0
    lat_deg = np.degrees(2.0 * np.arctan(np.exp(my_arr / MERCATOR_R)) - math.pi / 2.0)
    if is_scalar:
        return float(lat_deg), float(lon_deg)
    return lat_deg, lon_deg


def _gcj_transform_lat(x: np.ndarray, y: np.ndarray) -> np.ndarray:
    ret = (
        -100.0
        + 2.0 * x
        + 3.0 * y
        + 0.2 * y * y
        + 0.1 * x * y
        + 0.2 * np.sqrt(np.abs(x))
    )
    ret += (20.0 * np.sin(6.0 * x * math.pi) + 20.0 * np.sin(2.0 * x * math.pi)) * 2.0 / 3.0
    ret += (20.0 * np.sin(y * math.pi) + 40.0 * np.sin(y / 3.0 * math.pi)) * 2.0 / 3.0
    ret += (160.0 * np.sin(y / 12.0 * math.pi) + 320.0 * np.sin(y * math.pi / 30.0)) * 2.0 / 3.0
    return ret


def _gcj_transform_lon(x: np.ndarray, y: np.ndarray) -> np.ndarray:
    ret = (
        300.0
        + x
        + 2.0 * y
        + 0.1 * x * x
        + 0.1 * x * y
        + 0.1 * np.sqrt(np.abs(x))
    )
    ret += (20.0 * np.sin(6.0 * x * math.pi) + 20.0 * np.sin(2.0 * x * math.pi)) * 2.0 / 3.0
    ret += (20.0 * np.sin(x * math.pi) + 40.0 * np.sin(x / 3.0 * math.pi)) * 2.0 / 3.0
    ret += (150.0 * np.sin(x / 12.0 * math.pi) + 300.0 * np.sin(x / 30.0 * math.pi)) * 2.0 / 3.0
    return ret


def wgs84_to_gcj02_vec(
    lat_deg: Union[float, np.ndarray],
    lon_deg: Union[float, np.ndarray],
) -> Tuple[Union[float, np.ndarray], Union[float, np.ndarray]]:
    """高精度向量化 WGS84/CGCS2000 → GCJ-02 火星坐标纠偏（仅对中国境内有效）。

    支持 Python 标量及任意形状 NumPy 数组，供高德/腾讯/国内谷歌图源精确对齐 CGCS2000 管网。
    """
    is_scalar = np.isscalar(lat_deg) and np.isscalar(lon_deg)
    lat = np.asarray(lat_deg, dtype=np.float64)
    lon = np.asarray(lon_deg, dtype=np.float64)

    in_china = (lon >= 72.004) & (lon <= 137.8347) & (lat >= 0.8293) & (lat <= 55.8271)
    dx = lon - 105.0
    dy = lat - 35.0
    dlat = _gcj_transform_lat(dx, dy)
    dlon = _gcj_transform_lon(dx, dy)

    rad_lat = np.radians(lat)
    magic = np.sin(rad_lat)
    magic = 1.0 - _GCJ_EE * magic * magic
    sqrt_magic = np.sqrt(magic)
    dlat = (dlat * 180.0) / ((_GCJ_A * (1.0 - _GCJ_EE)) / (magic * sqrt_magic) * math.pi)
    dlon = (dlon * 180.0) / (_GCJ_A / sqrt_magic * np.cos(rad_lat) * math.pi)

    gcj_lat = np.where(in_china, lat + dlat, lat)
    gcj_lon = np.where(in_china, lon + dlon, lon)
    if is_scalar:
        return float(gcj_lat), float(gcj_lon)
    return gcj_lat, gcj_lon


# =============================================================================
# 2.5 .ovmap 二进制解析器、全占位符 URL 构建器与 512px 象限裁剪
# =============================================================================
def _crs_label_from_type(crs_type: int) -> str:
    if crs_type == 1:
        return "GCJ-02 自动纠偏"
    if crs_type == 2:
        return "历史影像（私有协议）"
    return "WGS84"


def parse_ovmap(raw: bytes) -> Dict[str, Any]:
    """严格按奥维 .ovmap 二进制结构解析自定义图源列表，并合规跳过 geauth (0x00030000) 私有协议。"""
    if not isinstance(raw, (bytes, bytearray)) or len(raw) < 24:
        raise ValueError("无效的 .ovmap 文件（文件过短或格式损坏）。")
    if raw[:8] != OVMAP_MAGIC:
        raise ValueError("无效的 .ovmap 文件（头部魔数不匹配，非标准 OviOA 格式）。")

    expected_size = struct.unpack_from("<I", raw, 8)[0]
    try:
        dec = zlib.decompress(raw[24:])
    except zlib.error as exc:
        raise ValueError(f".ovmap 压缩数据解压失败，文件可能已损坏：{exc}") from exc

    if len(dec) != expected_size:
        raise ValueError(
            f".ovmap 解压长度校验不一致（期望 {expected_size} 字节，实际 {len(dec)} 字节），已中止解析。"
        )

    regular_sources: List[Dict[str, Any]] = []
    skipped_sources: List[Dict[str, Any]] = []
    pos = 0
    total_len = len(dec)

    while pos < total_len:
        if pos + 8 > total_len:
            raise ValueError(".ovmap 记录流在末尾意外截断。")
        payload_len = struct.unpack_from("<I", dec, pos)[0]
        rec_size = payload_len + 8
        if rec_size < 144 or pos + rec_size > total_len:
            raise ValueError(f".ovmap 记录块长度异常（偏移 {pos}，长度 {rec_size}）。")
        rec = dec[pos : pos + rec_size]
        pos += rec_size

        map_id, min_zoom, max_zoom, crs_type, layer_kind, port_packed, tile_size = struct.unpack_from("<7I", rec, 24)
        protocol_type = struct.unpack_from("<I", rec, 72)[0]
        port = port_packed & 0xFFFF
        sp_min = (port_packed >> 16) & 0xFF
        sp_max = (port_packed >> 24) & 0xFF

        offset = 128
        strs: List[str] = []
        for _ in range(4):
            if offset + 4 > rec_size:
                raise ValueError(".ovmap 字符串表越界，记录格式损坏。")
            str_len = struct.unpack_from("<I", rec, offset)[0]
            offset += 4
            if offset + str_len > rec_size:
                raise ValueError(".ovmap 字符串长度越界，记录格式损坏。")
            strs.append(rec[offset : offset + str_len].decode("utf-8", errors="replace").strip())
            offset += str_len

        name, host, path_tpl, group = strs
        crs_label = _crs_label_from_type(int(crs_type))

        if protocol_type == OVMAP_PROTO_GEAUTH:
            skipped_sources.append({
                "map_id": int(map_id),
                "name": name or f"未命名历史影像 #{map_id}",
                "group": group,
                "host": host,
                "min_zoom": int(min_zoom),
                "max_zoom": int(max_zoom),
                "crs_type": int(crs_type),
                "crs_label": crs_label,
                "tile_size": int(tile_size) if tile_size else 256,
                "protocol_type": int(protocol_type),
                "protocol_hex": f"0x{protocol_type:08X}",
                "reason": "Google Earth geauth 历史影像私有协议（0x00030000），非标准 XYZ，已按规范跳过",
            })
            continue

        if protocol_type not in (OVMAP_PROTO_HTTP, OVMAP_PROTO_HTTPS):
            skipped_sources.append({
                "map_id": int(map_id),
                "name": name or f"未命名图源 #{map_id}",
                "group": group,
                "host": host,
                "min_zoom": int(min_zoom),
                "max_zoom": int(max_zoom),
                "crs_type": int(crs_type),
                "crs_label": crs_label,
                "tile_size": int(tile_size) if tile_size else 256,
                "protocol_type": int(protocol_type),
                "protocol_hex": f"0x{protocol_type:08X}",
                "reason": f"未知私有协议（0x{protocol_type:08X}），非标准 HTTP/HTTPS XYZ，已跳过",
            })
            continue

        scheme = "https" if (protocol_type == OVMAP_PROTO_HTTPS or port == 443) else "http"
        is_512_quadrant = bool(
            int(tile_size) == 512 and any(tok in path_tpl for tok in ("{$x/2}", "{$y/2}", "{$z-1}"))
        )
        regular_sources.append({
            "map_id": int(map_id),
            "name": name or f"自定义图源 #{map_id}",
            "group": group,
            "host": host,
            "path": path_tpl,
            "scheme": scheme,
            "port": int(port),
            "sp_min": int(sp_min),
            "sp_max": int(sp_max),
            "min_zoom": int(min_zoom),
            "max_zoom": int(max_zoom),
            "crs_type": int(crs_type),
            "crs_label": crs_label,
            "layer_kind": int(layer_kind),
            "tile_size": int(tile_size) if tile_size else 256,
            "protocol_type": int(protocol_type),
            "is_512_quadrant": is_512_quadrant,
        })

    return {
        "ok": True,
        "total_count": len(regular_sources) + len(skipped_sources),
        "regular_count": len(regular_sources),
        "skipped_count": len(skipped_sources),
        "regular_sources": regular_sources,
        "skipped_sources": skipped_sources,
    }


def to_quadkey(x: int, y: int, z: int) -> str:
    """将标准 Web 墨卡托瓦片坐标 (x, y, z) 编码为 Bing Maps QuadKey。"""
    digits: List[str] = []
    ix, iy, iz = int(x), int(y), int(z)
    for i in range(iz, 0, -1):
        digit = 0
        mask = 1 << (i - 1)
        if (ix & mask) != 0:
            digit += 1
        if (iy & mask) != 0:
            digit += 2
        digits.append(str(digit))
    return "".join(digits)


def build_ovmap_tile_url(src: Dict[str, Any], x: int, y: int, z: int) -> str:
    """根据 .ovmap 图源记录构建单张瓦片请求 URL（支持全占位符与非标准端口）。"""
    if not isinstance(src, dict):
        raise ValueError("缺少有效的 .ovmap 图源配置对象。")

    protocol_type = int(src.get("protocol_type", 0))
    if protocol_type == OVMAP_PROTO_GEAUTH:
        raise ValueError("该图源属于 Google Earth geauth 历史影像私有协议（0x00030000），已按合规规范禁止拉取。")
    if protocol_type not in (OVMAP_PROTO_HTTP, OVMAP_PROTO_HTTPS):
        raise ValueError(f"不支持的 .ovmap 协议类型：0x{protocol_type:08X}。")

    host_tpl = str(src.get("host") or "").strip()
    path_tpl = str(src.get("path") or "").strip()
    if not host_tpl:
        raise ValueError("所选 .ovmap 图源缺少主机地址（host）。")
    if path_tpl and not path_tpl.startswith("/"):
        path_tpl = "/" + path_tpl

    port = int(src.get("port", 80) or 0)
    sp_min = int(src.get("sp_min", 0) or 0)
    sp_max = int(src.get("sp_max", sp_min) or 0)
    if sp_max < sp_min:
        sp_max = sp_min

    ix, iy, iz = int(x), int(y), int(z)
    scheme = "https" if (protocol_type == OVMAP_PROTO_HTTPS or port == 443) else "http"
    port_part = "" if port in (0, 80, 443) else f":{port}"
    sp = sp_min + ((ix + iy) % max(1, sp_max - sp_min + 1))
    quadkey = to_quadkey(ix, iy, iz)
    galileo = "Galileo"[: (3 * ix + iy) % 8]
    y_inv = (1 << iz) - 1 - iy
    z_m1 = max(0, iz - 1)
    x_d2 = ix // 2
    y_d2 = iy // 2
    x_d16 = ix // 16
    y_d16 = iy // 16

    def _subst(tpl: str) -> str:
        s = tpl
        s = s.replace("{$serverpart}", str(sp))
        s = s.replace("{$x}{$y}{$z}{4}", quadkey)
        s = s.replace("{$Galileo}", galileo)
        s = s.replace("{$y!}", str(y_inv))
        s = s.replace("{$z-1}", str(z_m1))
        s = s.replace("{$x/2}", str(x_d2))
        s = s.replace("{$y/2}", str(y_d2))
        s = s.replace("{$x/16}", str(x_d16))
        s = s.replace("{$y/16}", str(y_d16))
        s = s.replace("{$x}", str(ix))
        s = s.replace("{$y}", str(iy))
        s = s.replace("{$z}", str(iz))
        return s

    return f"{scheme}://{_subst(host_tpl)}{port_part}{_subst(path_tpl)}"


def _is_ovmap_512_quadrant(ovmap_source: Optional[Dict[str, Any]]) -> bool:
    if not isinstance(ovmap_source, dict):
        return False
    try:
        ts = int(ovmap_source.get("tile_size") or 256)
    except (TypeError, ValueError):
        ts = 256
    if ts != 512:
        return False
    path_tpl = str(ovmap_source.get("path") or "")
    return any(tok in path_tpl for tok in ("{$x/2}", "{$y/2}", "{$z-1}"))


def crop_512_quadrant(parent_im: Image.Image, child_x: int, child_y: int) -> Image.Image:
    """将 512×512 父瓦片按 (child_x % 2, child_y % 2) 精确裁剪为标准 256×256 子瓦片象限。"""
    rgb_im = parent_im.convert("RGB")
    if rgb_im.size != (TILE_SIZE * 2, TILE_SIZE * 2):
        rgb_im = rgb_im.resize((TILE_SIZE * 2, TILE_SIZE * 2), Image.Resampling.LANCZOS)
    qx = int(child_x) & 1
    qy = int(child_y) & 1
    return rgb_im.crop((qx * TILE_SIZE, qy * TILE_SIZE, (qx + 1) * TILE_SIZE, (qy + 1) * TILE_SIZE))


def make_safe_tile_slug(
    source: str,
    ovmap_source: Optional[Dict[str, Any]] = None,
    custom_url: str = "",
) -> str:
    """生成安全、确定、绝对不含密钥 tk/token 的本地瓦块子目录名。"""
    src = str(source or "esri").strip().lower()
    if src == "esri":
        return "esri"
    if src == "ovmap" and isinstance(ovmap_source, dict):
        map_id = ovmap_source.get("map_id")
        raw_name = str(ovmap_source.get("name") or "").strip()
        host_clean = str(ovmap_source.get("host") or "").strip().lower()
        clean_name = re.sub(r"[^A-Za-z0-9_\-\u4e00-\u9fff]+", "_", raw_name).strip("_")[:28]
        # 仅对无密钥字段做短摘要，防止同名图源冲突且绝不暴露 path 中的 tk/token
        sig = f"{map_id}:{raw_name}:{host_clean}:{ovmap_source.get('tile_size', 256)}:{ovmap_source.get('crs_type', 0)}"
        short_hash = hashlib.sha1(sig.encode("utf-8")).hexdigest()[:6]
        prefix = f"ovmap_{map_id}" if map_id is not None and str(map_id).isdigit() else "ovmap"
        if clean_name:
            return f"{prefix}_{clean_name}_{short_hash}"
        return f"{prefix}_{short_hash}"
    if src == "custom_xyz":
        parsed = urllib.parse.urlparse(str(custom_url or "").strip())
        host_part = re.sub(r"[^A-Za-z0-9_\-]+", "_", (parsed.hostname or "xyz")).strip("_")[:24] or "xyz"
        # 剥离 query 参数（避免把 tk/token 纳入目录名），仅哈希 scheme + netloc + path
        sig = f"{parsed.scheme}://{parsed.netloc}{parsed.path}"
        short_hash = hashlib.sha1(sig.encode("utf-8")).hexdigest()[:8]
        return f"xyz_{host_part}_{short_hash}"
    return re.sub(r"[^A-Za-z0-9_\-]+", "_", src).strip("_")[:32] or "tiles"


# =============================================================================
# 3. 工程外包框提取与缓存路径管理
# =============================================================================
def safe_project_cache_id(project_id: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_\-\u4e00-\u9fff]+", "_", str(project_id or "default").strip())
    cleaned = cleaned.strip("_.")
    return cleaned[:64] if cleaned else "default"


def get_project_cache_dir(cache_root: Path, project_id: str) -> Path:
    return Path(cache_root) / safe_project_cache_id(project_id)


def compute_recommended_bounds(
    bundle: Dict[str, Any],
    pad_ratio: float = 0.12,
    min_pad_m: float = 120.0,
) -> List[float]:
    """从工程数据包 nodes + terrain.tin 提取精确外包框并四周外扩（默认 12%，至少 120 m）。"""
    xs: List[float] = []
    ys: List[float] = []

    meta = bundle.get("meta") or {}
    origin = meta.get("origin") or {}
    ox = float(origin.get("x") or 0.0)
    oy = float(origin.get("y") or 0.0)

    for node in bundle.get("nodes") or []:
        if not isinstance(node, dict):
            continue
        nx = node.get("x")
        ny = node.get("y")
        if nx is not None and ny is not None:
            fx, fy = float(nx), float(ny)
            if math.isfinite(fx) and math.isfinite(fy):
                xs.append(fx)
                ys.append(fy)
                continue
        lg = node.get("local_ground")
        if isinstance(lg, (list, tuple)) and len(lg) >= 2:
            xs.append(ox + float(lg[0]))
            ys.append(oy + float(lg[1]))

    terrain = bundle.get("terrain") or {}
    tin = terrain.get("tin") or {}
    tin_verts = tin.get("vertices_local") or tin.get("verts") or []
    for v in tin_verts:
        if isinstance(v, (list, tuple)) and len(v) >= 2:
            xs.append(ox + float(v[0]))
            ys.append(oy + float(v[1]))

    if not xs or not ys:
        raise ValueError("当前工程数据包中缺少有效节点或地形坐标，无法计算底图范围。")

    raw_xmin = min(xs)
    raw_xmax = max(xs)
    raw_ymin = min(ys)
    raw_ymax = max(ys)

    dx = max(1.0, raw_xmax - raw_xmin)
    dy = max(1.0, raw_ymax - raw_ymin)
    pad_x = max(float(min_pad_m), dx * float(pad_ratio))
    pad_y = max(float(min_pad_m), dy * float(pad_ratio))

    return [
        round(raw_xmin - pad_x, 3),
        round(raw_ymin - pad_y, 3),
        round(raw_xmax + pad_x, 3),
        round(raw_ymax + pad_y, 3),
    ]


def get_basemap_cache_status(
    cache_root: Path,
    project_id: str,
    bundle: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """查询指定工程的底图缓存状态（绝不含任何密钥信息）。"""
    proj_dir = get_project_cache_dir(cache_root, project_id)
    img_path = proj_dir / "basemap.jpg"
    meta_path = proj_dir / "basemap_meta.json"

    recommended_bounds: Optional[List[float]] = None
    if bundle is not None:
        try:
            recommended_bounds = compute_recommended_bounds(bundle)
        except Exception:
            recommended_bounds = None

    has_basemap = False
    meta_data: Optional[Dict[str, Any]] = None
    if img_path.is_file() and img_path.stat().st_size > 0 and meta_path.is_file():
        try:
            loaded = json.loads(meta_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict) and isinstance(loaded.get("bounds"), list) and len(loaded["bounds"]) == 4:
                meta_data = _sanitize_meta_dict(loaded)
                has_basemap = True
        except Exception:
            has_basemap = False
            meta_data = None

    ts = ""
    if has_basemap and meta_data:
        ts = re.sub(r"[^0-9]", "", str(meta_data.get("updated_at") or ""))[:14]

    return {
        "ok": True,
        "has_basemap": has_basemap,
        "project_id": project_id,
        "meta": meta_data,
        "image_url": f"/api/basemap/image?v={ts}" if has_basemap else None,
        "dem_url": f"/api/basemap/dem?v={ts}" if has_basemap else None,
        "recommended_bounds": recommended_bounds,
    }


def clear_basemap_cache(
    cache_root: Path,
    project_id: str,
    tile_root_dir: Optional[Path] = None,
    clear_tiles: bool = False,
) -> Dict[str, Any]:
    """清空指定工程的合成底图预览缓存（basemap.jpg / meta / dem），默认保留源文件夹内原始瓦块。"""
    proj_dir = get_project_cache_dir(cache_root, project_id)
    dem_path = proj_dir / "basemap_dem.json"
    if dem_path.is_file():
        try:
            dem_path.unlink()
        except OSError:
            pass
    if proj_dir.exists():
        shutil.rmtree(proj_dir, ignore_errors=True)

    tiles_cleared = False
    if clear_tiles and tile_root_dir is not None:
        t_dir = Path(tile_root_dir)
        if t_dir.exists():
            shutil.rmtree(t_dir, ignore_errors=True)
            tiles_cleared = True

    msg = (
        "已清除当前工程的合成底图缓存、三维高程缓存及原始瓦块目录。"
        if tiles_cleared
        else "已清除当前工程的合成底图预览及三维高程缓存（源文件夹内已下载的原始瓦块已保留）。"
    )
    return {"ok": True, "project_id": project_id, "tiles_cleared": tiles_cleared, "message": msg}


def _sanitize_meta_dict(meta: Dict[str, Any]) -> Dict[str, Any]:
    """白名单过滤缓存元数据，确保永不落盘或泄露任何密钥/敏感 URL。"""
    allowed_keys = (
        "project_id",
        "bounds",
        "source",
        "source_label",
        "zoom",
        "central_meridian",
        "width",
        "height",
        "tile_count",
        "tiles_from_cache",
        "tiles_downloaded",
        "failed_tiles",
        "tile_dir_rel",
        "crs_type",
        "crs_label",
        "tile_size",
        "attribution",
        "updated_at",
    )
    out: Dict[str, Any] = {}
    for k in allowed_keys:
        if k in meta:
            out[k] = meta[k]
    return out


# =============================================================================
# 4. 瓦片范围计算、并发拉取与向量化正射双线性重采样
# =============================================================================
def _mercator_to_tile_range(
    mx_min: float,
    my_min: float,
    mx_max: float,
    my_max: float,
    zoom: int,
) -> Tuple[int, int, int, int, int]:
    """计算 Web 墨卡托外包框在缩放级 zoom 下覆盖的瓦片索引范围 [tx_min..tx_max], [ty_min..ty_max]。"""
    n = 1 << int(zoom)
    world_span = 2.0 * MERCATOR_ORIGIN_SHIFT

    tx_min = int(math.floor((mx_min + MERCATOR_ORIGIN_SHIFT) / world_span * n))
    tx_max = int(math.floor((mx_max + MERCATOR_ORIGIN_SHIFT) / world_span * n))
    # Web 墨卡托 Y 向北增大，瓦片行号 ty 向南增大
    ty_min = int(math.floor((MERCATOR_ORIGIN_SHIFT - my_max) / world_span * n))
    ty_max = int(math.floor((MERCATOR_ORIGIN_SHIFT - my_min) / world_span * n))

    tx_min = max(0, min(n - 1, tx_min))
    tx_max = max(0, min(n - 1, tx_max))
    ty_min = max(0, min(n - 1, ty_min))
    ty_max = max(0, min(n - 1, ty_max))

    count = (tx_max - tx_min + 1) * (ty_max - ty_min + 1)
    return tx_min, tx_max, ty_min, ty_max, count


def _select_zoom(
    mx_min: float,
    my_min: float,
    mx_max: float,
    my_max: float,
    zoom_opt: Union[str, int, None],
    max_source_zoom: int = 18,
    min_source_zoom: int = 1,
) -> Tuple[int, int, int, int, int, int]:
    """根据用户指定或 auto 策略选定缩放级别，并校验硬上限 400 张瓦片。"""
    z_cap = max(1, min(18, int(max_source_zoom) if max_source_zoom else 18))
    z_floor = max(1, min(z_cap, int(min_source_zoom) if min_source_zoom else 1))

    if zoom_opt is None or str(zoom_opt).strip().lower() in ("", "auto"):
        # 自动选择使瓦片总数处于 24 ~ 260 之间的最高清晰度级别
        fallback_choice: Optional[Tuple[int, int, int, int, int, int]] = None
        low_z = min(11, z_cap)
        for z in range(z_cap, max(z_floor, low_z) - 1, -1):
            tx0, tx1, ty0, ty1, cnt = _mercator_to_tile_range(mx_min, my_min, mx_max, my_max, z)
            if AUTO_ZOOM_MIN_TILES <= cnt <= AUTO_ZOOM_MAX_TILES:
                return z, tx0, tx1, ty0, ty1, cnt
            if cnt <= MAX_TILES_HARD_LIMIT and fallback_choice is None:
                fallback_choice = (z, tx0, tx1, ty0, ty1, cnt)
        if fallback_choice is not None:
            return fallback_choice
        raise ValueError("当前工程坐标范围过大，即便降至低缩放级别仍超过 400 张瓦片上限，请检查工程坐标或改用本地 GeoTIFF 导入。")

    try:
        z = int(zoom_opt)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"无效的缩放级别：{zoom_opt}（支持 auto 或 10~19 的整数）。") from exc
    if z < 10 or z > 19:
        raise ValueError(f"缩放级别 {z} 超出允许范围（支持 10 ~ 19）。")

    if max_source_zoom and z > int(max_source_zoom):
        z = max(z_floor, int(max_source_zoom))

    tx0, tx1, ty0, ty1, cnt = _mercator_to_tile_range(mx_min, my_min, mx_max, my_max, z)
    if cnt > MAX_TILES_HARD_LIMIT:
        raise ValueError(
            f"缩放级别 {z} 覆盖范围需拉取 {cnt} 张瓦片，超出单次硬上限（{MAX_TILES_HARD_LIMIT} 张），"
            f"请调低缩放级别（如 {max(10, z - 1)} 级）或选用「自动推荐」。"
        )
    return z, tx0, tx1, ty0, ty1, cnt


def _build_tile_url(
    source: str,
    z: int,
    x: int,
    y: int,
    custom_url: str = "",
    ovmap_source: Optional[Dict[str, Any]] = None,
) -> str:
    if source == "esri":
        return f"https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}"
    if source == "ovmap":
        if not isinstance(ovmap_source, dict):
            raise ValueError("缺少 .ovmap 图源配置，请先在弹窗中选择有效图源。")
        return build_ovmap_tile_url(ovmap_source, x, y, z)
    if source == "custom_xyz":
        tms_y = (1 << z) - 1 - y
        sub = (x + y) % 4
        url = str(custom_url or "").strip()
        url = url.replace("{-y}", str(tms_y))
        url = url.replace("{z}", str(z)).replace("{x}", str(x)).replace("{y}", str(y))
        url = url.replace("{s}", str(sub))
        return url
    raise ValueError(f"不支持的在线瓦片图源：{source}")


def _load_cached_tile_image(tile_path: Path) -> Optional[Image.Image]:
    """尝试从本地源文件夹瓦块缓存读取并校验单张瓦片，损坏则返回 None。"""
    if not tile_path.is_file():
        return None
    try:
        if tile_path.stat().st_size <= 0:
            return None
        with Image.open(tile_path) as im:
            im.load()
            return im.convert("RGB")
    except Exception:
        return None


def _atomic_write_bytes(target_path: Path, data: bytes) -> None:
    """原子落盘单张瓦片字节流，避免并发写冲突产生半截文件。"""
    tmp_path = target_path.with_name(f".{target_path.name}.{threading.get_ident()}.tmp")
    try:
        tmp_path.write_bytes(data)
        os.replace(tmp_path, target_path)
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def _download_tile_raw_and_image(
    url: str,
    timeout_sec: float = DEFAULT_TIMEOUT_SEC,
    retries: int = 1,
) -> Tuple[Optional[bytes], Optional[Image.Image]]:
    """下载单张瓦片、校验 HTTP 200 及 PIL 图像可解码性（自动过滤限流 HTML 页，失败重试 retries 次）。"""
    for _attempt in range(retries + 1):
        try:
            req = urllib.request.Request(
                url,
                headers={
                    "User-Agent": DEFAULT_USER_AGENT,
                    "Accept": "image/avif,image/webp,image/png,image/jpeg,*/*;q=0.8",
                },
            )
            with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
                status = getattr(resp, "status", 200)
                if status != 200:
                    raise urllib.error.HTTPError(url, status, f"HTTP {status}", resp.headers, None)
                raw = resp.read()
            if not raw:
                raise ValueError("空瓦片响应")
            with Image.open(io.BytesIO(raw)) as im:
                im.load()
                rgb = im.convert("RGB")
            return raw, rgb
        except Exception:
            continue
    return None, None


def _fetch_or_load_tile(
    url: str,
    tile_path: Optional[Path],
    timeout_sec: float = DEFAULT_TIMEOUT_SEC,
    retries: int = 1,
) -> Tuple[Optional[Image.Image], bool]:
    """优先命中本地瓦块缓存；未命中则在线下载、解码校验通过后原子保存至源文件夹。

    返回 (rgb_image_or_None, from_cache)。
    """
    if tile_path is not None:
        cached_im = _load_cached_tile_image(tile_path)
        if cached_im is not None:
            return cached_im, True

    raw, rgb = _download_tile_raw_and_image(url, timeout_sec=timeout_sec, retries=retries)
    if rgb is None:
        return None, False

    if tile_path is not None and raw:
        try:
            _atomic_write_bytes(tile_path, raw)
        except OSError:
            pass
    return rgb, False


def _resample_mercator_canvas_to_cgcs(
    canvas_rgb: np.ndarray,
    zoom: int,
    tx_min: int,
    ty_min: int,
    bounds: Sequence[float],
    central_meridian_deg: float,
    max_dim: int = 2048,
    use_gcj02: bool = False,
) -> np.ndarray:
    """将 Web 墨卡托瓦片拼接大图精确双线性重采样为 CGCS2000 正北朝上正射影像。

    - 若 use_gcj02=True，逐像素将 CGCS2000 反算大地坐标经高精度 WGS84 → GCJ-02 纠偏后再采样，
      确保高德/腾讯/国内谷歌等火星坐标底图与 CGCS2000 管网亚米级重合。
    - 输出数组 shape=(out_h, out_w, 3), dtype=uint8：
      第 0 行 = y_max（北边），末行 = y_min（南边）；第 0 列 = x_min（西边），末列 = x_max（东边）。
    """
    x_min, y_min, x_max, y_max = [float(v) for v in bounds]
    span_x = x_max - x_min
    span_y = y_max - y_min
    if span_x <= 0 or span_y <= 0:
        raise ValueError("工程底图坐标范围无效（x_max <= x_min 或 y_max <= y_min）。")

    if span_x >= span_y:
        out_w = int(max_dim)
        out_h = max(64, int(round(max_dim * (span_y / span_x))))
    else:
        out_h = int(max_dim)
        out_w = max(64, int(round(max_dim * (span_x / span_y))))

    canvas_h, canvas_w = canvas_rgb.shape[:2]
    n_tiles = float(1 << int(zoom))
    world_span = 2.0 * MERCATOR_ORIGIN_SHIFT
    px_per_m = (n_tiles * TILE_SIZE) / world_span
    ox_px = float(tx_min * TILE_SIZE)
    oy_px = float(ty_min * TILE_SIZE)

    # 像素中心坐标（西->东，北->南）
    xs_1d = x_min + (np.arange(out_w, dtype=np.float64) + 0.5) * (span_x / out_w)
    ys_1d = y_max - (np.arange(out_h, dtype=np.float64) + 0.5) * (span_y / out_h)

    out_rgb = np.zeros((out_h, out_w, 3), dtype=np.uint8)
    chunk_rows = 256

    for r0 in range(0, out_h, chunk_rows):
        r1 = min(out_h, r0 + chunk_rows)
        y_chunk = ys_1d[r0:r1]
        grid_x, grid_y = np.meshgrid(xs_1d, y_chunk)

        lat, lon = gk_to_latlon(grid_x, grid_y, central_meridian_deg=central_meridian_deg)
        if use_gcj02:
            lat, lon = wgs84_to_gcj02_vec(lat, lon)
        mx, my = latlon_to_mercator(lat, lon)

        # 映射至拼接大图的浮点像素坐标（减去 0.5 对齐像素中心）
        sx = (mx + MERCATOR_ORIGIN_SHIFT) * px_per_m - ox_px - 0.5
        sy = (MERCATOR_ORIGIN_SHIFT - my) * px_per_m - oy_px - 0.5

        sx = np.clip(sx, 0.0, float(canvas_w - 1) - 1e-6)
        sy = np.clip(sy, 0.0, float(canvas_h - 1) - 1e-6)

        x0 = np.floor(sx).astype(np.int32)
        y0 = np.floor(sy).astype(np.int32)
        x1 = np.minimum(x0 + 1, canvas_w - 1)
        y1 = np.minimum(y0 + 1, canvas_h - 1)

        wx = (sx - x0).astype(np.float32)[..., None]
        wy = (sy - y0).astype(np.float32)[..., None]

        p00 = canvas_rgb[y0, x0].astype(np.float32)
        p10 = canvas_rgb[y0, x1].astype(np.float32)
        p01 = canvas_rgb[y1, x0].astype(np.float32)
        p11 = canvas_rgb[y1, x1].astype(np.float32)

        top = p00 * (1.0 - wx) + p10 * wx
        bot = p01 * (1.0 - wx) + p11 * wx
        val = top * (1.0 - wy) + bot * wy
        out_rgb[r0:r1] = np.clip(np.rint(val), 0, 255).astype(np.uint8)

    return out_rgb


def _format_rel_tile_dir(tile_dir: Optional[Path], rel_base: Optional[Path]) -> str:
    if tile_dir is None:
        return ""
    if rel_base is not None:
        try:
            return tile_dir.resolve().relative_to(rel_base.resolve()).as_posix()
        except ValueError:
            pass
    return tile_dir.as_posix()


def fetch_online_basemap(
    bundle: Dict[str, Any],
    cache_root: Path,
    project_id: str,
    source: str = "esri",
    zoom: Union[str, int, None] = "auto",
    central_meridian_deg: float = 105.0,
    custom_url: str = "",
    gcj02: bool = False,
    ovmap_source: Optional[Dict[str, Any]] = None,
    bounds: Optional[Sequence[float]] = None,
    max_dim: Optional[int] = None,
    tile_root_dir: Optional[Path] = None,
    tile_rel_base: Optional[Path] = None,
) -> Dict[str, Any]:
    """在线拉取瓦片（优先命中源文件夹本地瓦块）、双线性重采样为正射影像并写入工程级缓存。

    合规与隐私保证：
    - ovmap_source 与 custom_url 仅在本次内存请求中使用，绝不写入缓存元数据或日志；
    - 检测到 geauth (0x00030000) 私有协议立即拒绝；
    - 原始瓦块保存在 `tile_root_dir / <safe_source_slug> / z{z} /`，目录名绝不含 tk/token。
    """
    src = str(source or "esri").strip().lower()
    if src not in ("esri", "ovmap", "custom_xyz"):
        raise ValueError(f"不支持的在线图源类型：{src}（支持 esri / ovmap / custom_xyz）。")

    url_tpl = ""
    use_gcj02 = False
    crs_type = 0
    tile_size = 256
    max_source_zoom = 18
    min_source_zoom = 1
    source_label = SOURCE_META[src]["label"]
    attribution = SOURCE_META[src]["attribution"]

    if src == "ovmap":
        if not isinstance(ovmap_source, dict):
            raise ValueError("已选择第三方 .ovmap 图源，请先导入 .ovmap 文件并选择一条可用图源。")
        proto = int(ovmap_source.get("protocol_type", 0))
        if proto == OVMAP_PROTO_GEAUTH:
            raise ValueError("所选图源为 Google Earth geauth 历史影像私有协议（0x00030000），非标准 XYZ，已按规范跳过。")
        if proto not in (OVMAP_PROTO_HTTP, OVMAP_PROTO_HTTPS):
            raise ValueError(f"所选 .ovmap 图源协议不支持（0x{proto:08X}）。")
        if not str(ovmap_source.get("host") or "").strip():
            raise ValueError("所选 .ovmap 图源缺少有效主机地址（host）。")
        crs_type = int(ovmap_source.get("crs_type", 0) or 0)
        use_gcj02 = (crs_type == 1)
        tile_size = int(ovmap_source.get("tile_size", 256) or 256)
        max_source_zoom = int(ovmap_source.get("max_zoom", 18) or 18)
        min_source_zoom = int(ovmap_source.get("min_zoom", 1) or 1)
        ov_name = str(ovmap_source.get("name") or "").strip() or f"自定义图源 #{ovmap_source.get('map_id', '')}"
        source_label = ov_name
        attribution = f"{ov_name}（.ovmap）"
    elif src == "custom_xyz":
        url_tpl = str(custom_url or "").strip()
        if not url_tpl or not (url_tpl.startswith("http://") or url_tpl.startswith("https://")):
            raise ValueError("自定义 XYZ 模板必须以 http:// 或 https:// 开头。")
        if "{z}" not in url_tpl or "{x}" not in url_tpl or ("{y}" not in url_tpl and "{-y}" not in url_tpl):
            raise ValueError("自定义 XYZ 模板必须包含 {z}、{x} 以及 {y}（或 {-y}）占位符。")
        use_gcj02 = bool(gcj02)
        crs_type = 1 if use_gcj02 else 0
        source_label = "自定义在线瓦片影像"
    else:
        crs_type = 0
        use_gcj02 = False

    crs_label = "GCJ-02 自动纠偏" if use_gcj02 else "WGS84"

    try:
        cm = float(central_meridian_deg)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"中央经线参数无效：{central_meridian_deg}") from exc
    if not (72.0 <= cm <= 138.0):
        raise ValueError(f"中央经线 {cm}° 超出常规中国工程区范围（72° ~ 138°E），请检查输入。")

    if bounds is not None and len(bounds) == 4:
        b = [float(v) for v in bounds]
        if b[2] <= b[0] or b[3] <= b[1]:
            raise ValueError("自定义坐标范围无效（x_max 必须大于 x_min，y_max 必须大于 y_min）。")
    else:
        b = compute_recommended_bounds(bundle)

    x_min, y_min, x_max, y_max = b

    # 采样 4 个角点 + 4 条边中点转至 Web 墨卡托（GCJ-02 图源先纠偏再算瓦片外包框，杜绝边界漏瓦片）
    sample_xs = np.array(
        [x_min, x_max, x_min, x_max, 0.5 * (x_min + x_max), 0.5 * (x_min + x_max), x_min, x_max],
        dtype=np.float64,
    )
    sample_ys = np.array(
        [y_min, y_min, y_max, y_max, y_min, y_max, 0.5 * (y_min + y_max), 0.5 * (y_min + y_max)],
        dtype=np.float64,
    )
    s_lat, s_lon = gk_to_latlon(sample_xs, sample_ys, central_meridian_deg=cm)
    if use_gcj02:
        s_lat, s_lon = wgs84_to_gcj02_vec(s_lat, s_lon)
    s_mx, s_my = latlon_to_mercator(s_lat, s_lon)

    mx_min, mx_max = float(np.min(s_mx)), float(np.max(s_mx))
    my_min, my_max = float(np.min(s_my)), float(np.max(s_my))

    chosen_z, tx_min, tx_max, ty_min, ty_max, grid_tile_count = _select_zoom(
        mx_min,
        my_min,
        mx_max,
        my_max,
        zoom,
        max_source_zoom=max_source_zoom,
        min_source_zoom=min_source_zoom,
    )

    # 准备源文件夹原始瓦块持久化目录
    tile_source_dir: Optional[Path] = None
    tile_zoom_dir: Optional[Path] = None
    if tile_root_dir is not None:
        slug = make_safe_tile_slug(src, ovmap_source=ovmap_source, custom_url=url_tpl)
        tile_source_dir = Path(tile_root_dir) / slug
        tile_zoom_dir = tile_source_dir / f"z{chosen_z}"
        tile_zoom_dir.mkdir(parents=True, exist_ok=True)
    tile_dir_rel = _format_rel_tile_dir(tile_source_dir, tile_rel_base)

    cols = tx_max - tx_min + 1
    rows = ty_max - ty_min + 1
    canvas_w = cols * TILE_SIZE
    canvas_h = rows * TILE_SIZE
    canvas_im = Image.new("RGB", (canvas_w, canvas_h), (14, 21, 33))

    coords = [(tx, ty) for ty in range(ty_min, ty_max + 1) for tx in range(tx_min, tx_max + 1)]
    is_512_quad = (src == "ovmap") and _is_ovmap_512_quadrant(ovmap_source)

    succeeded = 0
    failed = 0
    tiles_from_cache = 0
    tiles_downloaded = 0

    if is_512_quad:
        # 512px 大字版：按父瓦片 (px=x//2, py=y//2, pz=max(0, z-1)) 去重下载并缓存 1 次
        parent_coords = sorted({(tx // 2, ty // 2) for tx, ty in coords})
        total_fetch_units = len(parent_coords)
        parent_images: Dict[Tuple[int, int], Image.Image] = {}

        def _fetch_parent(px: int, py: int) -> Tuple[int, int, Optional[Image.Image], bool]:
            url = _build_tile_url("ovmap", chosen_z, px * 2, py * 2, ovmap_source=ovmap_source)
            tpath = (tile_zoom_dir / f"p_{px}_{py}.img") if tile_zoom_dir is not None else None
            im, from_cache = _fetch_or_load_tile(url, tpath, timeout_sec=DEFAULT_TIMEOUT_SEC, retries=1)
            return px, py, im, from_cache

        with ThreadPoolExecutor(max_workers=DEFAULT_MAX_WORKERS) as pool:
            futs = [pool.submit(_fetch_parent, px, py) for px, py in parent_coords]
            for fut in as_completed(futs):
                px, py, pim, from_cache = fut.result()
                if pim is not None:
                    parent_images[(px, py)] = pim
                    succeeded += 1
                    if from_cache:
                        tiles_from_cache += 1
                    else:
                        tiles_downloaded += 1
                else:
                    failed += 1

        for tx, ty in coords:
            pim = parent_images.get((tx // 2, ty // 2))
            if pim is not None:
                quad_im = crop_512_quadrant(pim, tx, ty)
                canvas_im.paste(quad_im, ((tx - tx_min) * TILE_SIZE, (ty - ty_min) * TILE_SIZE))
    else:
        total_fetch_units = grid_tile_count

        def _fetch_standard(tx: int, ty: int) -> Tuple[int, int, Optional[Image.Image], bool]:
            url = _build_tile_url(src, chosen_z, tx, ty, custom_url=url_tpl, ovmap_source=ovmap_source)
            tpath = (tile_zoom_dir / f"{tx}_{ty}.img") if tile_zoom_dir is not None else None
            im, from_cache = _fetch_or_load_tile(url, tpath, timeout_sec=DEFAULT_TIMEOUT_SEC, retries=1)
            if im is not None and im.size != (TILE_SIZE, TILE_SIZE):
                im = im.resize((TILE_SIZE, TILE_SIZE), Image.Resampling.LANCZOS)
            return tx, ty, im, from_cache

        with ThreadPoolExecutor(max_workers=DEFAULT_MAX_WORKERS) as pool:
            futs = [pool.submit(_fetch_standard, tx, ty) for tx, ty in coords]
            for fut in as_completed(futs):
                tx, ty, tile_im, from_cache = fut.result()
                if tile_im is not None:
                    canvas_im.paste(tile_im, ((tx - tx_min) * TILE_SIZE, (ty - ty_min) * TILE_SIZE))
                    succeeded += 1
                    if from_cache:
                        tiles_from_cache += 1
                    else:
                        tiles_downloaded += 1
                else:
                    failed += 1

    if succeeded == 0:
        if src == "esri":
            raise RuntimeError(
                "Esri 卫星瓦片全部下载失败，请检查本机是否能访问 server.arcgisonline.com，"
                "或切换至第三方 .ovmap 图源 / 本地 GeoTIFF 离线导入。"
            )
        if src == "ovmap":
            raise RuntimeError(
                f"第三方图源「{source_label}」瓦片全部下载失败（0/{total_fetch_units}），"
                "可能原因：① 该第三方图源域名已失效或需要特殊网络；② 目标服务器限流/返回非图片错误页；"
                "③ 当前缩放级别超出该图源有效层级。请切换其他可用图源或调低缩放级别重试。"
            )
        raise RuntimeError("自定义 XYZ 瓦片全部下载失败，请核对 URL 模板占位符、服务连通性及是否被限流。")

    if succeeded < max(1, int(total_fetch_units * 0.5)):
        raise RuntimeError(
            f"在线瓦片失败率过高（成功 {succeeded}/{total_fetch_units}，失败 {failed}），"
            "已中止保存以避免残缺底图，请稍后重试或切换图源。"
        )

    # 决定输出分辨率（兼容所有 WebGL 4096 纹理上限）
    if max_dim is None:
        target_max_dim = 3072 if chosen_z >= 18 else 2048
    else:
        target_max_dim = max(512, min(3072, int(max_dim)))

    canvas_np = np.asarray(canvas_im, dtype=np.uint8)
    ortho_np = _resample_mercator_canvas_to_cgcs(
        canvas_rgb=canvas_np,
        zoom=chosen_z,
        tx_min=tx_min,
        ty_min=ty_min,
        bounds=b,
        central_meridian_deg=cm,
        max_dim=target_max_dim,
        use_gcj02=use_gcj02,
    )

    out_h, out_w = ortho_np.shape[:2]
    proj_dir = get_project_cache_dir(cache_root, project_id)
    proj_dir.mkdir(parents=True, exist_ok=True)
    img_path = proj_dir / "basemap.jpg"
    meta_path = proj_dir / "basemap_meta.json"

    out_im = Image.fromarray(ortho_np, mode="RGB")
    out_im.save(img_path, format="JPEG", quality=90, optimize=True)

    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    meta = _sanitize_meta_dict({
        "project_id": project_id,
        "bounds": [round(v, 4) for v in b],
        "source": src,
        "source_label": source_label,
        "zoom": chosen_z,
        "central_meridian": cm,
        "width": out_w,
        "height": out_h,
        "tile_count": total_fetch_units,
        "tiles_from_cache": tiles_from_cache,
        "tiles_downloaded": tiles_downloaded,
        "failed_tiles": failed,
        "tile_dir_rel": tile_dir_rel,
        "crs_type": crs_type,
        "crs_label": crs_label,
        "tile_size": tile_size,
        "attribution": attribution,
        "updated_at": now_iso,
    })
    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")

    ts = re.sub(r"[^0-9]", "", now_iso)[:14]
    save_hint = f"，瓦块已保存至 {tile_dir_rel}" if tile_dir_rel else ""
    fail_hint = f" / 失败 {failed}" if failed else ""
    msg = (
        f"已加载【{source_label}】（Z{chosen_z} · {crs_label} · "
        f"本地命中 {tiles_from_cache} / 新下载 {tiles_downloaded} 块{fail_hint}{save_hint}）"
    )
    return {
        "ok": True,
        "meta": meta,
        "image_url": f"/api/basemap/image?v={ts}",
        "message": msg,
    }


# =============================================================================
# 5. 本地 GeoTIFF / 世界文件（.tfw/.jgw/.pgw）解析与入库
# =============================================================================
def _parse_worldfile_bounds(
    worldfile_text: str,
    img_w: int,
    img_h: int,
) -> Tuple[List[float], bool]:
    """解析 6 行 ESRI 世界文件，返回 (bounds=[x_min, y_min, x_max, y_max], needs_flip_y)。"""
    lines = [ln.strip() for ln in str(worldfile_text or "").splitlines() if ln.strip()]
    if len(lines) < 6:
        raise ValueError("世界文件格式不正确，至少需要 6 行数字（A, D, B, E, C, F）。")
    try:
        a, d, b, e, c, f = [float(lines[i]) for i in range(6)]
    except ValueError as exc:
        raise ValueError("世界文件包含非数字内容，请检查是否为标准 .tfw/.jgw/.pgw 文件。") from exc

    if a == 0 or e == 0:
        raise ValueError("世界文件像元分辨率为 0，无法地理配准。")

    # (C, F) 为左上像素 (0, 0) 的像素中心坐标，换算至左上外角 (-0.5, -0.5)
    x00 = c - 0.5 * a - 0.5 * b
    y00 = f - 0.5 * d - 0.5 * e
    corners = [
        (x00, y00),
        (x00 + a * img_w, y00 + d * img_w),
        (x00 + b * img_h, y00 + e * img_h),
        (x00 + a * img_w + b * img_h, y00 + d * img_w + e * img_h),
    ]
    xs = [pt[0] for pt in corners]
    ys = [pt[1] for pt in corners]
    needs_flip_y = e > 0.0
    return [min(xs), min(ys), max(xs), max(ys)], needs_flip_y


def _parse_geotiff_tags_bounds(im: Image.Image) -> Optional[Tuple[List[float], bool]]:
    """从 Pillow TIFF tag_v2 读取 GeoTIFF 地理配准标签（33550+33922 或 34264）。"""
    tags = getattr(im, "tag_v2", None)
    if not tags:
        return None

    img_w, img_h = im.size

    # 优先处理 33550 (ModelPixelScaleTag) + 33922 (ModelTiepointTag)
    pixel_scale = tags.get(33550)
    tiepoints = tags.get(33922)
    if pixel_scale and tiepoints and len(pixel_scale) >= 2 and len(tiepoints) >= 6:
        sx = float(pixel_scale[0])
        sy = float(pixel_scale[1])
        ti, tj = float(tiepoints[0]), float(tiepoints[1])
        tx, ty = float(tiepoints[3]), float(tiepoints[4])
        if sx > 0 and sy > 0:
            x_min = tx - ti * sx
            y_max = ty + tj * sy
            x_max = x_min + img_w * sx
            y_min = y_max - img_h * sy
            return [x_min, y_min, x_max, y_max], False

    # 备选：34264 (ModelTransformationTag, 4x4 仿射矩阵)
    trans = tags.get(34264)
    if trans and len(trans) >= 16:
        a, b, _c, tx = float(trans[0]), float(trans[1]), float(trans[2]), float(trans[3])
        d, e, _f, ty = float(trans[4]), float(trans[5]), float(trans[6]), float(trans[7])
        corners = [
            (tx, ty),
            (tx + a * img_w, ty + d * img_w),
            (tx + b * img_h, ty + e * img_h),
            (tx + a * img_w + b * img_h, ty + d * img_w + e * img_h),
        ]
        xs = [pt[0] for pt in corners]
        ys = [pt[1] for pt in corners]
        needs_flip_y = e > 0.0
        return [min(xs), min(ys), max(xs), max(ys)], needs_flip_y

    return None


def _convert_image_to_rgb(im: Image.Image) -> Image.Image:
    """兼容 8-bit/16-bit/RGBA/灰度影像，安全转换为标准 8-bit RGB。"""
    if im.mode == "RGB":
        return im
    if im.mode in ("RGBA", "LA"):
        bg = Image.new("RGB", im.size, (14, 21, 33))
        rgba = im.convert("RGBA")
        bg.paste(rgba, mask=rgba.split()[3])
        return bg
    if im.mode in ("I;16", "I;16B", "I;16L", "I", "F"):
        arr = np.asarray(im, dtype=np.float32)
        lo, hi = float(np.percentile(arr, 1)), float(np.percentile(arr, 99))
        if hi <= lo:
            hi = lo + 1.0
        norm = np.clip((arr - lo) / (hi - lo) * 255.0, 0, 255).astype(np.uint8)
        return Image.fromarray(norm, mode="L").convert("RGB")
    return im.convert("RGB")


def import_geotiff_basemap(
    cache_root: Path,
    project_id: str,
    filename: str,
    image_bytes: bytes,
    worldfile_text: Optional[str] = None,
    bounds: Optional[Sequence[float]] = None,
    central_meridian_deg: float = 105.0,
    max_dim: int = 3072,
    project_bounds_hint: Optional[Sequence[float]] = None,
) -> Dict[str, Any]:
    """解析本地 GeoTIFF / 带世界文件影像，缩放至 <=3072px 并保存为当前工程底图缓存。"""
    if not image_bytes:
        raise ValueError("上传的影像文件内容为空。")

    try:
        im = Image.open(io.BytesIO(image_bytes))
        im.load()
    except Exception as exc:
        raise ValueError(f"无法解析影像文件「{filename}」，请确认格式为有效的 GeoTIFF / JPG / PNG：{exc}") from exc

    img_w, img_h = im.size
    if img_w <= 0 or img_h <= 0:
        raise ValueError("影像分辨率无效。")

    resolved_bounds: Optional[List[float]] = None
    needs_flip_y = False
    georef_method = "手动四角范围"

    if bounds is not None and len(bounds) == 4:
        try:
            b_user = [float(v) for v in bounds]
        except (TypeError, ValueError) as exc:
            raise ValueError("手动输入的四角坐标包含非法数字。") from exc
        if not all(math.isfinite(v) for v in b_user) or b_user[2] <= b_user[0] or b_user[3] <= b_user[1]:
            raise ValueError("手动四角坐标范围无效（需满足 x_max > x_min 且 y_max > y_min）。")
        resolved_bounds = b_user

    if resolved_bounds is None and worldfile_text and str(worldfile_text).strip():
        resolved_bounds, needs_flip_y = _parse_worldfile_bounds(worldfile_text, img_w, img_h)
        georef_method = "世界文件 (.tfw/.jgw/.pgw)"

    if resolved_bounds is None:
        tag_res = _parse_geotiff_tags_bounds(im)
        if tag_res is not None:
            resolved_bounds, needs_flip_y = tag_res
            georef_method = "GeoTIFF 内嵌地理标签"

    if resolved_bounds is None:
        raise ValueError(
            f"未在「{filename}」中检测到 GeoTIFF 地理配准标签（33550/33922/34264），"
            "请同时上传对应的 .tfw/.jgw/.pgw 坐标文件，或在弹窗中手动填写四角坐标 [x_min, y_min, x_max, y_max]。"
        )

    # 若 GeoTIFF 坐标是 WGS84/CGCS2000 经纬度（度数范围），自动投影至 CGCS2000 平面坐标
    x0, y0, x1, y1 = resolved_bounds
    if -180.0 <= x0 <= 180.0 and -180.0 <= x1 <= 180.0 and -90.0 <= y0 <= 90.0 and -90.0 <= y1 <= 90.0:
        cm = float(central_meridian_deg)
        c_lons = np.array([x0, x1, x0, x1], dtype=np.float64)
        c_lats = np.array([y0, y0, y1, y1], dtype=np.float64)
        e_arr, n_arr = latlon_to_gk(c_lats, c_lons, central_meridian_deg=cm)
        resolved_bounds = [
            float(np.min(e_arr)),
            float(np.min(n_arr)),
            float(np.max(e_arr)),
            float(np.max(n_arr)),
        ]
    else:
        # 若 GeoTIFF 带带号（>= 1e6）而当前工程不带带号，自动剥离带号对齐
        if x0 >= 1_000_000.0 and project_bounds_hint and float(project_bounds_hint[0]) < 1_000_000.0:
            zone = math.floor(x0 / 1_000_000.0)
            resolved_bounds = [x0 - zone * 1_000_000.0, y0, x1 - zone * 1_000_000.0, y1]

    rgb_im = _convert_image_to_rgb(im)
    if needs_flip_y:
        rgb_im = rgb_im.transpose(Image.Transpose.FLIP_TOP_BOTTOM)

    cap = max(512, min(3072, int(max_dim)))
    cur_w, cur_h = rgb_im.size
    if max(cur_w, cur_h) > cap:
        scale = cap / float(max(cur_w, cur_h))
        new_w = max(1, int(round(cur_w * scale)))
        new_h = max(1, int(round(cur_h * scale)))
        rgb_im = rgb_im.resize((new_w, new_h), Image.Resampling.LANCZOS)

    out_w, out_h = rgb_im.size
    proj_dir = get_project_cache_dir(cache_root, project_id)
    proj_dir.mkdir(parents=True, exist_ok=True)
    img_path = proj_dir / "basemap.jpg"
    meta_path = proj_dir / "basemap_meta.json"
    rgb_im.save(img_path, format="JPEG", quality=90, optimize=True)

    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    src_info = SOURCE_META["geotiff"]
    meta = _sanitize_meta_dict({
        "project_id": project_id,
        "bounds": [round(float(v), 4) for v in resolved_bounds],
        "source": "geotiff",
        "source_label": f"{src_info['label']} · {georef_method}",
        "zoom": None,
        "central_meridian": float(central_meridian_deg),
        "width": out_w,
        "height": out_h,
        "tile_count": 1,
        "tiles_from_cache": 0,
        "tiles_downloaded": 0,
        "failed_tiles": 0,
        "crs_type": 0,
        "crs_label": "CGCS2000",
        "attribution": src_info["attribution"],
        "updated_at": now_iso,
    })
    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")

    ts = re.sub(r"[^0-9]", "", now_iso)[:14]
    return {
        "ok": True,
        "meta": meta,
        "image_url": f"/api/basemap/image?v={ts}",
        "message": f"本地影像导入完成（{georef_method}，{out_w}×{out_h} px）",
    }


def decode_base64_image(b64_text: str) -> bytes:
    """安全解码前端传入的 Base64 影像字符串（自动兼容 data:image/...;base64, 前缀）。"""
    text = str(b64_text or "").strip()
    if not text:
        raise ValueError("未提供影像文件内容（image_base64 为空）。")
    if "," in text[:128] and text[:40].lower().startswith("data:"):
        text = text.split(",", 1)[1]
    try:
        return base64.b64decode(text, validate=False)
    except Exception as exc:
        raise ValueError(f"影像 Base64 解码失败：{exc}") from exc


# =============================================================================
# 6. 全区域连续 3D 起伏卫星真山体高程格网引擎（纯 NumPy，< 0.5s）
# =============================================================================
def _bounds_close(a: Sequence[float], b: Sequence[float], tol: float = 0.05) -> bool:
    if not isinstance(a, (list, tuple)) or not isinstance(b, (list, tuple)):
        return False
    if len(a) != 4 or len(b) != 4:
        return False
    try:
        return all(abs(float(x) - float(y)) <= tol for x, y in zip(a, b))
    except (TypeError, ValueError):
        return False


def build_basemap_elevation_grid(
    bundle: Dict[str, Any],
    bounds: Sequence[float],
    nx: int = 108,
    ny: int = 168,
) -> Dict[str, Any]:
    """构建覆盖整个底图外包框的连续 3D 高程格网（纯 NumPy，管廊内精确锁定 TIN，外围自然延展山体）。

    行列顺序与 Three.js ``PlaneGeometry(w, h, nx - 1, ny - 1)`` 旋转 ``-Math.PI/2`` 完全一致：
    - row 0 = 北边 ``y_max``，row ``ny - 1`` = 南边 ``y_min``
    - col 0 = 西边 ``x_min``，col ``nx - 1`` = 东边 ``x_max``
    """
    if not isinstance(bounds, (list, tuple)) or len(bounds) != 4:
        raise ValueError("构建底图三维高程格网需要合法的 4 元素 bounds=[x_min, y_min, x_max, y_max]。")
    x_min, y_min, x_max, y_max = [float(v) for v in bounds]
    if not all(math.isfinite(v) for v in (x_min, y_min, x_max, y_max)) or x_max <= x_min or y_max <= y_min:
        raise ValueError("底图坐标范围无效（需满足 x_max > x_min 且 y_max > y_min）。")

    nx = max(4, int(nx))
    ny = max(4, int(ny))

    meta = bundle.get("meta") or {}
    origin = meta.get("origin") or {}
    ox = float(origin.get("x") or 0.0)
    oy = float(origin.get("y") or 0.0)
    oz = float(origin.get("z") or 0.0)

    xs = np.linspace(x_min, x_max, nx, dtype=np.float64)
    ys = np.linspace(y_max, y_min, ny, dtype=np.float64)  # row 0 = 北 (y_max), row ny-1 = 南 (y_min)
    dx_cell = (x_max - x_min) / float(nx - 1)
    dy_cell = (y_max - y_min) / float(ny - 1)

    z_grid = np.zeros((ny, nx), dtype=np.float64)
    known_mask = np.zeros((ny, nx), dtype=bool)

    # -------------------------------------------------------------------------
    # 第一层（核心区精确锁定）：用重心坐标将实测 TIN 三角形精确光栅化至规则格网
    # -------------------------------------------------------------------------
    terrain = bundle.get("terrain") or {}
    tin = terrain.get("tin") or {}
    raw_verts = tin.get("vertices_local") or tin.get("verts") or []
    raw_indices = tin.get("indices") or []

    if len(raw_verts) >= 3 and len(raw_indices) >= 3:
        verts_arr = np.asarray(raw_verts, dtype=np.float64)
        idx_arr = np.asarray(raw_indices, dtype=np.int64)
        n_tris = idx_arr.size // 3
        if verts_arr.ndim == 2 and verts_arr.shape[1] >= 3 and n_tris > 0:
            tris = idx_arr[: n_tris * 3].reshape(n_tris, 3)
            wx_all = verts_arr[:, 0] + ox
            wy_all = verts_arr[:, 1] + oy
            lz_all = verts_arr[:, 2]

            x0_arr = wx_all[tris[:, 0]]
            y0_arr = wy_all[tris[:, 0]]
            z0_arr = lz_all[tris[:, 0]]
            x1_arr = wx_all[tris[:, 1]]
            y1_arr = wy_all[tris[:, 1]]
            z1_arr = lz_all[tris[:, 1]]
            x2_arr = wx_all[tris[:, 2]]
            y2_arr = wy_all[tris[:, 2]]
            z2_arr = lz_all[tris[:, 2]]

            # 预计算每三角形包围盒与有向面积分母
            tri_xmin = np.minimum(np.minimum(x0_arr, x1_arr), x2_arr)
            tri_xmax = np.maximum(np.maximum(x0_arr, x1_arr), x2_arr)
            tri_ymin = np.minimum(np.minimum(y0_arr, y1_arr), y2_arr)
            tri_ymax = np.maximum(np.maximum(y0_arr, y1_arr), y2_arr)
            denom_arr = (y1_arr - y2_arr) * (x0_arr - x2_arr) + (x2_arr - x1_arr) * (y0_arr - y2_arr)

            valid_tri_ids = np.nonzero(
                (np.abs(denom_arr) > 1e-10)
                & (tri_xmax >= x_min)
                & (tri_xmin <= x_max)
                & (tri_ymax >= y_min)
                & (tri_ymin <= y_max)
            )[0]

            c0_all = np.clip(np.floor((tri_xmin - x_min) / dx_cell).astype(np.int64), 0, nx - 1)
            c1_all = np.clip(np.ceil((tri_xmax - x_min) / dx_cell).astype(np.int64), 0, nx - 1)
            r0_all = np.clip(np.floor((y_max - tri_ymax) / dy_cell).astype(np.int64), 0, ny - 1)
            r1_all = np.clip(np.ceil((y_max - tri_ymin) / dy_cell).astype(np.int64), 0, ny - 1)

            eps_bary = -1e-6
            for tid in valid_tri_ids:
                r0 = int(r0_all[tid])
                r1 = int(r1_all[tid])
                c0 = int(c0_all[tid])
                c1 = int(c1_all[tid])
                if r0 > r1 or c0 > c1:
                    continue

                x0, y0, z0 = float(x0_arr[tid]), float(y0_arr[tid]), float(z0_arr[tid])
                x1, y1, z1 = float(x1_arr[tid]), float(y1_arr[tid]), float(z1_arr[tid])
                x2, y2, z2 = float(x2_arr[tid]), float(y2_arr[tid]), float(z2_arr[tid])
                inv_denom = 1.0 / float(denom_arr[tid])

                sub_x = xs[c0 : c1 + 1][None, :]
                sub_y = ys[r0 : r1 + 1][:, None]

                w0 = ((y1 - y2) * (sub_x - x2) + (x2 - x1) * (sub_y - y2)) * inv_denom
                w1 = ((y2 - y0) * (sub_x - x2) + (x0 - x2) * (sub_y - y2)) * inv_denom
                w2 = 1.0 - w0 - w1

                inside = (w0 >= eps_bary) & (w1 >= eps_bary) & (w2 >= eps_bary)
                if np.any(inside):
                    sub_z = w0 * z0 + w1 * z1 + w2 * z2
                    z_slice = z_grid[r0 : r1 + 1, c0 : c1 + 1]
                    m_slice = known_mask[r0 : r1 + 1, c0 : c1 + 1]
                    z_slice[inside] = sub_z[inside]
                    m_slice[inside] = True

    # 补充节点地面高程：无 TIN 项目全部用节点锚定；有 TIN 项目仅补齐未落入三角形的窄支线像元
    nodes = bundle.get("nodes") or []
    if nodes:
        node_sum: Dict[Tuple[int, int], float] = {}
        node_cnt: Dict[Tuple[int, int], int] = {}
        for nd in nodes:
            if not isinstance(nd, dict):
                continue
            wx = nd.get("x")
            wy = nd.get("y")
            wz = nd.get("final_elev")
            if wx is not None and wy is not None and wz is not None:
                fx, fy, flz = float(wx), float(wy), float(wz) - oz
            else:
                lg = nd.get("local_ground")
                if not (isinstance(lg, (list, tuple)) and len(lg) >= 3):
                    continue
                fx, fy, flz = ox + float(lg[0]), oy + float(lg[1]), float(lg[2])
            if not (math.isfinite(fx) and math.isfinite(fy) and math.isfinite(flz)):
                continue
            c = int(round((fx - x_min) / dx_cell))
            r = int(round((y_max - fy) / dy_cell))
            if 0 <= r < ny and 0 <= c < nx and not known_mask[r, c]:
                key = (r, c)
                node_sum[key] = node_sum.get(key, 0.0) + flz
                node_cnt[key] = node_cnt.get(key, 0) + 1
        for (r, c), s_val in node_sum.items():
            z_grid[r, c] = s_val / float(node_cnt[(r, c)])
            known_mask[r, c] = True

    # -------------------------------------------------------------------------
    # 第二层（外围区域自然平滑延展山体）：边界 IDW 初值 + 55 轮各向同性拉普拉斯松弛
    # -------------------------------------------------------------------------
    known_count = int(np.count_nonzero(known_mask))
    total_cells = nx * ny
    if 0 < known_count < total_cells:
        # 仅取 known_mask 与外围相邻的边界点作为 IDW 源，大幅提速且无缝衔接
        padded_known = np.pad(known_mask, 1, mode="edge")
        has_unknown_nb = (
            (~padded_known[:-2, 1:-1])
            | (~padded_known[2:, 1:-1])
            | (~padded_known[1:-1, :-2])
            | (~padded_known[1:-1, 2:])
        )
        boundary_mask = known_mask & has_unknown_nb
        if not np.any(boundary_mask):
            boundary_mask = known_mask

        br, bc = np.nonzero(boundary_mask)
        bx = (xs[bc] - x_min).astype(np.float32)
        by = (ys[br] - y_min).astype(np.float32)
        bz = z_grid[br, bc].astype(np.float32)

        ur, uc = np.nonzero(~known_mask)
        ux = (xs[uc] - x_min).astype(np.float32)
        uy = (ys[ur] - y_min).astype(np.float32)
        uz = np.empty(ur.size, dtype=np.float64)

        # 分块向量化高次反距离加权 IDW（p=4，float32 相对坐标），紧贴管廊边坡零陡坎、无 Voronoi 棱线且耗时 < 0.1s
        chunk_sz = 1024
        eps_d2 = np.float32(max(1.0, (dx_cell * dy_cell) * 0.05))
        for s in range(0, ur.size, chunk_sz):
            e = min(ur.size, s + chunk_sz)
            ddx = ux[s:e, None] - bx[None, :]
            ddy = uy[s:e, None] - by[None, :]
            inv_d2 = np.float32(1.0) / (ddx * ddx + ddy * ddy + eps_d2)
            w = inv_d2 * inv_d2
            uz[s:e] = (w @ bz) / np.sum(w, axis=1)

        z_grid[ur, uc] = uz

        # 55 轮 8 邻域拉普拉斯松弛，每轮强制钉死 known_mask 精确 TIN 高程
        z_known_vals = z_grid[known_mask].copy()
        for _ in range(55):
            p = np.pad(z_grid, 1, mode="edge")
            smooth = (
                2.0 * (p[:-2, 1:-1] + p[2:, 1:-1] + p[1:-1, :-2] + p[1:-1, 2:])
                + (p[:-2, :-2] + p[:-2, 2:] + p[2:, :-2] + p[2:, 2:])
            ) * (1.0 / 12.0)
            z_grid = smooth
            z_grid[known_mask] = z_known_vals

    # 安全清理异常值
    if not np.all(np.isfinite(z_grid)):
        z_grid = np.nan_to_num(z_grid, nan=0.0, posinf=0.0, neginf=0.0)

    lz_min = float(np.min(z_grid))
    lz_max = float(np.max(z_grid))
    lz_list = [round(float(v), 2) for v in z_grid.ravel()]

    return {
        "nx": nx,
        "ny": ny,
        "bounds": [round(v, 4) for v in (x_min, y_min, x_max, y_max)],
        "z_origin": round(oz, 4),
        "z_min": round(oz + lz_min, 3),
        "z_max": round(oz + lz_max, 3),
        "lz_min": round(lz_min, 3),
        "lz_max": round(lz_max, 3),
        "known_cells": known_count,
        "lz_list": lz_list,
    }


def get_or_build_basemap_dem(
    bundle: Dict[str, Any],
    cache_root: Path,
    project_id: str,
    bounds: Optional[Sequence[float]] = None,
    nx: int = 108,
    ny: int = 168,
    force_rebuild: bool = False,
) -> Dict[str, Any]:
    """读取或按需即时生成并缓存当前工程的 3D 起伏底图高程格网（basemap_dem.json）。"""
    proj_dir = get_project_cache_dir(cache_root, project_id)
    meta_path = proj_dir / "basemap_meta.json"
    dem_path = proj_dir / "basemap_dem.json"

    target_bounds: Optional[List[float]] = None
    if bounds is not None and len(bounds) == 4:
        target_bounds = [float(v) for v in bounds]
    elif meta_path.is_file():
        try:
            meta_obj = json.loads(meta_path.read_text(encoding="utf-8"))
            if isinstance(meta_obj, dict) and isinstance(meta_obj.get("bounds"), list) and len(meta_obj["bounds"]) == 4:
                target_bounds = [float(v) for v in meta_obj["bounds"]]
        except Exception:
            target_bounds = None

    if target_bounds is None:
        raise FileNotFoundError("当前工程尚未缓存卫星底图，无法生成对应的三维高程格网。")

    oz = float(((bundle.get("meta") or {}).get("origin") or {}).get("z") or 0.0)

    if not force_rebuild and dem_path.is_file():
        try:
            cached = json.loads(dem_path.read_text(encoding="utf-8"))
            if (
                isinstance(cached, dict)
                and int(cached.get("nx", 0)) == int(nx)
                and int(cached.get("ny", 0)) == int(ny)
                and isinstance(cached.get("lz_list"), list)
                and len(cached["lz_list"]) == int(nx) * int(ny)
                and abs(float(cached.get("z_origin", oz)) - oz) <= 1e-2
                and _bounds_close(cached.get("bounds") or [], target_bounds, tol=0.05)
            ):
                return cached
        except Exception:
            pass

    dem_data = build_basemap_elevation_grid(bundle=bundle, bounds=target_bounds, nx=nx, ny=ny)
    proj_dir.mkdir(parents=True, exist_ok=True)
    tmp_path = dem_path.with_suffix(".json.tmp")
    tmp_path.write_text(json.dumps(dem_data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    os.replace(tmp_path, dem_path)
    return dem_data
