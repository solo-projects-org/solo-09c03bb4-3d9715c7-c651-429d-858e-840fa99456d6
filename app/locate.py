"""沿街普查台账对照核心算法。

输入（与现有 /simplify 同一套米制图式）：

* 街坊 FeatureCollection：无洞 Polygon、无缝不重叠，properties 中带街坊标识；
* 一条有向的米制 LineString（也接受 Feature 包裹的 LineString）。

输出覆盖全程的里程区间，逐段给出左/右街坊号，规则与需求逐条对应：

* 里程自起点按经过次序累计，折返路段另计（弧长参数天然如此）；
* 分界里程归后一段（半开区间 [from, to)），全程终点并入末段；
* 线在街坊内部时左右同号；沿共边走时左右各标紧贴路线的街坊，
  窄街坊按真实邻接标记，不被跳过；图外一侧留空（null）；
* 反向沿同一条共边走时，切线反向，左右自动互换；
* 只保留正长度区间，并合并左右归属相同的相邻区间。

实现思路：用全部街坊边界与路线求交，交点/重叠端点按弧长切成事件里程；
事件之间路线与街坊的拓扑关系恒定，取区间中点判一次左右即可。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Iterator

from shapely.geometry import (
    GeometryCollection,
    LineString,
    LinearRing,
    MultiLineString,
    MultiPoint,
    MultiPolygon,
    Point,
    Polygon,
)
from shapely.ops import unary_union

# 相对浮点容差：事件去重、正长度判定
_REL_EPS = 1e-10
# 输出里程保留毫米位
_MILEAGE_DECIMALS = 3


class LocateInputError(ValueError):
    """输入数据不满足前置条件，对应 HTTP 422。"""


@dataclass
class Block:
    block_id: str
    polygon: Polygon


# --------------------------------------------------------------------------- #
# 输入解析与校验
# --------------------------------------------------------------------------- #

def _clean_coord(coord: Any, context: str) -> tuple[float, float]:
    if not isinstance(coord, (list, tuple)) or len(coord) < 2:
        raise LocateInputError(f"{context} 坐标格式错误，应为至少两个数值的数组")
    try:
        x, y = float(coord[0]), float(coord[1])
    except (TypeError, ValueError) as exc:
        raise LocateInputError(f"{context} 坐标不是数值") from exc
    if not (math.isfinite(x) and math.isfinite(y)):
        raise LocateInputError(f"{context} 坐标包含非有限数值")
    return x, y


def parse_blocks(fc: dict, block_id_field: str) -> list[Block]:
    if not isinstance(fc, dict) or fc.get("type") != "FeatureCollection":
        raise LocateInputError("blocks 必须是 GeoJSON FeatureCollection")
    features = fc.get("features")
    if not isinstance(features, list) or not features:
        raise LocateInputError("blocks.features 不能为空")

    blocks: list[Block] = []
    seen_ids: set[str] = set()
    for fi, feat in enumerate(features):
        if not isinstance(feat, dict) or feat.get("type") != "Feature":
            raise LocateInputError(f"第 {fi} 个要素不是 GeoJSON Feature")
        props = feat.get("properties") or {}
        block_id = str(props.get(block_id_field, fi))
        if block_id in seen_ids:
            raise LocateInputError(f"街坊标识重复：{block_id}")
        seen_ids.add(block_id)

        geom = feat.get("geometry")
        if not isinstance(geom, dict):
            raise LocateInputError(f"街坊 {block_id} 缺少 geometry")
        if geom.get("type") != "Polygon":
            raise LocateInputError(
                f"街坊 {block_id} 几何类型为 {geom.get('type')}，本服务仅支持无洞 Polygon"
            )
        raw_rings = geom.get("coordinates")
        if not isinstance(raw_rings, list) or not raw_rings:
            raise LocateInputError(f"街坊 {block_id} 坐标为空")
        if len(raw_rings) != 1:
            raise LocateInputError(f"街坊 {block_id} 含洞或多环，本服务仅支持无洞 Polygon")

        ring = [_clean_coord(c, f"街坊 {block_id}") for c in raw_rings[0]]
        if len(ring) < 4:
            raise LocateInputError(f"街坊 {block_id} 环顶点不足，无法构成面")
        if ring[0] != ring[-1]:
            raise LocateInputError(f"街坊 {block_id} 环未闭合（首尾点不一致）")
        ring = ring[:-1]
        if len(set(ring)) != len(ring):
            raise LocateInputError(f"街坊 {block_id} 环内存在重复顶点")

        poly = Polygon(ring)
        if not poly.is_valid:
            raise LocateInputError(f"街坊 {block_id} 原始多边形无效（自交等）")
        if poly.area <= 0.0:
            raise LocateInputError(f"街坊 {block_id} 面积为 0，不是有效面")
        blocks.append(Block(block_id=block_id, polygon=poly))

    _validate_no_overlap(blocks)
    return blocks


def _validate_no_overlap(blocks: list[Block]) -> None:
    """入口拓扑校验：任意两街坊不得有面积重叠（允许共边、共点）。"""
    for i in range(len(blocks)):
        for j in range(i + 1, len(blocks)):
            a, b = blocks[i], blocks[j]
            inter = a.polygon.intersection(b.polygon)
            limit = _REL_EPS * max(1.0, a.polygon.area, b.polygon.area)
            if inter.area > limit:
                raise LocateInputError(
                    f"街坊 {a.block_id} 与 {b.block_id} 存在面积重叠，"
                    "本服务要求输入为无缝且不重叠的街坊划分"
                )


def parse_route(route: Any) -> LineString:
    """接受 LineString 几何对象，或 Feature 包裹的 LineString。"""
    if not isinstance(route, dict):
        raise LocateInputError("route 必须是 GeoJSON LineString 或包裹它的 Feature")
    geom: Any = route
    if route.get("type") == "Feature":
        geom = route.get("geometry")
    if not isinstance(geom, dict) or geom.get("type") != "LineString":
        raise LocateInputError("route 必须是有向 LineString（不接受 MultiLineString）")
    raw = geom.get("coordinates")
    if not isinstance(raw, list) or len(raw) < 2:
        raise LocateInputError("路线坐标点不足，至少需要两个点")

    coords = [_clean_coord(c, "路线") for c in raw]
    # 连续重复点不产生线段，折叠后再判定
    deduped: list[tuple[float, float]] = []
    for c in coords:
        if not deduped or c != deduped[-1]:
            deduped.append(c)
    if len(deduped) < 2:
        raise LocateInputError("路线没有有效线段：所有坐标点重合")

    line = LineString(deduped)
    if not line.is_valid:
        raise LocateInputError("路线几何无效")
    if line.length <= 0.0:
        raise LocateInputError("路线没有有效线段：总长度为 0")
    return line


# --------------------------------------------------------------------------- #
# 事件里程：路线与街坊边界的全部交点/重叠端点
# --------------------------------------------------------------------------- #

def _iter_boundary_points(geom: Any) -> Iterator[Point]:
    """把路线∩边界的结果展开为点（重叠线段取其折点，端点即进出事件）。"""
    if geom is None or geom.is_empty:
        return
    if isinstance(geom, Point):
        yield geom
    elif isinstance(geom, (LineString, LinearRing)):
        for c in geom.coords:
            yield Point(c)
    elif isinstance(geom, Polygon):
        for c in geom.exterior.coords:
            yield Point(c)
    elif isinstance(
        geom, (MultiPoint, MultiLineString, MultiPolygon, GeometryCollection)
    ):
        for sub in geom.geoms:
            yield from _iter_boundary_points(sub)
    # 其余类型在“线∩线”结果中不会出现


def _cut_events(line: LineString, blocks: list[Block]) -> list[float]:
    length = line.length
    events: set[float] = {0.0, length}
    boundary = unary_union([b.polygon.boundary for b in blocks])
    intersection = line.intersection(boundary)
    for pt in _iter_boundary_points(intersection):
        s = line.project(pt)
        if not math.isfinite(s):
            continue
        events.add(min(max(s, 0.0), length))

    tol = max(1e-9, length * _REL_EPS)
    ordered = sorted(events)
    unique: list[float] = []
    for s in ordered:
        if not unique or s - unique[-1] > tol:
            unique.append(s)
    # 保证端点严格保留
    unique[0] = 0.0
    unique[-1] = length
    return unique


# --------------------------------------------------------------------------- #
# 中点处的左右街坊判定
# --------------------------------------------------------------------------- #

def _tangent_at(line: LineString, s: float) -> tuple[float, float]:
    """弧长 s 处前进方向的单位切向量（端点取相邻段方向）。"""
    coords = list(line.coords)
    cum = 0.0
    target = min(max(s, 0.0), line.length)
    for i in range(len(coords) - 1):
        ax, ay = coords[i]
        bx, by = coords[i + 1]
        seg_len = math.hypot(bx - ax, by - ay)
        if cum + seg_len >= target or i == len(coords) - 2:
            if seg_len == 0.0:
                continue
            return (bx - ax) / seg_len, (by - ay) / seg_len
        cum += seg_len
    raise LocateInputError("路线切向量计算失败")  # 理论不可达


def _local_clearance(poly: Polygon, pt: Point) -> float:
    """点到该面所有“非邻接边”的最小距离，作为探针长度的安全上界。"""
    ring = list(poly.exterior.coords)[:-1]
    incident: list[int] = []
    others: list[float] = []
    for i in range(len(ring)):
        edge = LineString([ring[i], ring[(i + 1) % len(ring)]])
        if edge.distance(pt) <= _REL_EPS * max(1.0, poly.length):
            incident.append(i)
        else:
            others.append(edge.distance(pt))
    if not incident:  # 点不在边界上时不应走到这里，稳妥起见给包围盒尺度
        return max(poly.bounds[2] - poly.bounds[0], poly.bounds[3] - poly.bounds[1])
    if not others:  # 三角形等极少边情形：退回包围盒尺度
        return max(poly.bounds[2] - poly.bounds[0], poly.bounds[3] - poly.bounds[1])
    return min(others)


def _sides_at(
    line: LineString, s: float, blocks: list[Block]
) -> tuple[str | None, str | None]:
    pt = line.interpolate(s)
    covering = [b for b in blocks if b.polygon.covers(pt)]
    if not covering:
        # 路线此段在整图之外
        return None, None

    inside = [b for b in covering if b.polygon.contains(pt)]
    if inside:
        # 严格位于某街坊内部：两侧同号（无缝划分下至多一个面包含该点）
        bid = inside[0].block_id
        return bid, bid

    # 点落在一条或多条街坊边界上：沿路线法线向左右各打一个短探针。
    # 探针长度取各邻接街坊“到非邻接边最小净距”的一半，保证窄街坊也不会被跨过。
    clearance = min(_local_clearance(b.polygon, pt) for b in covering)
    scale = max(1.0, line.length)
    delta = min(0.5 * clearance, 0.5 * line.length)
    delta = max(delta, 1e-9 * scale)

    tx, ty = _tangent_at(line, s)
    nx, ny = -ty, tx  # 前进方向的左侧法向量
    left_pt = Point(pt.x + nx * delta, pt.y + ny * delta)
    right_pt = Point(pt.x - nx * delta, pt.y - ny * delta)

    left_id: str | None = None
    right_id: str | None = None
    for b in covering:
        # 共边两侧各一个面；交汇点处不朝该方向开口的面两个探针都不命中
        if left_id is None and b.polygon.covers(left_pt):
            left_id = b.block_id
        if right_id is None and b.polygon.covers(right_pt):
            right_id = b.block_id
    return left_id, right_id


# --------------------------------------------------------------------------- #
# 主流程
# --------------------------------------------------------------------------- #

def locate(blocks_fc: dict, route_geojson: dict, block_id_field: str = "block_id") -> dict:
    blocks = parse_blocks(blocks_fc, block_id_field)
    line = parse_route(route_geojson)
    length = line.length
    tol = max(1e-9, length * _REL_EPS)

    events = _cut_events(line, blocks)
    raw_segments: list[dict[str, Any]] = []
    for a, b in zip(events, events[1:]):
        if b - a <= tol:
            continue  # 只保留正长度区间
        mid = (a + b) / 2.0
        left_id, right_id = _sides_at(line, mid, blocks)
        raw_segments.append({"from": a, "to": b, "left": left_id, "right": right_id})

    if not raw_segments:
        raise LocateInputError("路线没有有效线段")

    # 合并左右归属相同的相邻区间（含两侧均为 null 的图外区间）
    merged: list[dict[str, Any]] = []
    for seg in raw_segments:
        if merged and merged[-1]["left"] == seg["left"] \
                and merged[-1]["right"] == seg["right"]:
            merged[-1]["to"] = seg["to"]
        else:
            merged.append(dict(seg))

    segments: list[dict[str, Any]] = []
    for seg in merged:
        from_m = round(float(seg["from"]), _MILEAGE_DECIMALS)
        to_m = round(float(seg["to"]), _MILEAGE_DECIMALS)
        if to_m <= from_m:
            continue  # 舍入后塌缩的数值伪区间
        segments.append({
            "from_m": from_m,
            "to_m": to_m,
            "left_block": seg["left"],
            "right_block": seg["right"],
        })
    if not segments:
        raise LocateInputError("路线没有有效线段")

    return {
        "length_m": round(float(length), _MILEAGE_DECIMALS),
        "units": "meters",
        "segments": segments,
    }
