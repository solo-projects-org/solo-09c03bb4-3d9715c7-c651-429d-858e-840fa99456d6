"""/locate 核心算法测试：共边折返、穿街坊、图外留空、合并与无效输入。"""

from __future__ import annotations

import pytest

from app.locate import LocateInputError, locate


def _ring(x0: float, x1: float, y0: float = 0.0, y1: float = 10.0) -> list:
    return [[[x0, y0], [x1, y0], [x1, y1], [x0, y1], [x0, y0]]]


def _blocks(items: list[tuple[str, tuple[float, ...]]], field: str = "block_id") -> dict:
    return {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "properties": {field: bid},
                "geometry": {"type": "Polygon", "coordinates": _ring(*box)},
            }
            for bid, box in items
        ],
    }


def _route(points: list[tuple[float, float]], feature: bool = False) -> dict:
    geom = {"type": "LineString", "coordinates": [list(p) for p in points]}
    if feature:
        return {"type": "Feature", "properties": {}, "geometry": geom}
    return geom


# L=[-10,0]，M=[0,5]（窄街坊，宽 5），R=[5,15]，y∈[0,10]
THREE = _blocks([("L", (-10, 0)), ("M", (0, 5)), ("R", (5, 15))])


def _ids(segments: list[dict]) -> list[tuple]:
    return [(s["left_block"], s["right_block"]) for s in segments]


def test_route_inside_single_block_marks_both_sides_same():
    result = locate(THREE, _route([(-9, 1), (-1, 9)]))
    assert result["segments"][0]["left_block"] == "L"
    assert result["segments"][0]["right_block"] == "L"
    # 全程在一个街坊内，合并为单段
    assert len(result["segments"]) == 1


def test_shared_edge_marks_adjacent_blocks_on_each_side():
    # 沿 L-M 共边 x=0 向北：左侧（西）为 L，右侧（东）为 M
    result = locate(THREE, _route([(0, 2), (0, 8)]))
    assert _ids(result["segments"]) == [("L", "M")]
    assert result["segments"][0] == {
        "from_m": 0.0, "to_m": 6.0,
        "left_block": "L", "right_block": "M",
    }


def test_reverse_direction_swaps_left_and_right():
    forward = locate(THREE, _route([(0, 0), (0, 10)]))
    backward = locate(THREE, _route([(0, 10), (0, 0)]))
    assert _ids(forward["segments"]) == [("L", "M")]
    assert _ids(backward["segments"]) == [("M", "L")]


def test_backtracking_along_shared_edge_counts_mileage_again_and_swaps():
    # 从 (0,0) 北上 6m 再原路南下回到起点：全程 12m，折返另计且左右互换
    result = locate(THREE, _route([(0, 0), (0, 6), (0, 0)]))
    assert result["length_m"] == 12.0
    segments = result["segments"]
    assert [(s["from_m"], s["to_m"]) for s in segments] == [(0.0, 6.0), (6.0, 12.0)]
    assert _ids(segments) == [("L", "M"), ("M", "L")]


def test_mileage_accumulates_in_traversal_order_on_polyline():
    # 两段直线：3m + 4m，共 7m；在共边 x=0 处左右归属切换
    result = locate(THREE, _route([(-3, 0), (0, 0), (0, 4)]))
    assert result["length_m"] == 7.0
    spans = [(s["from_m"], s["to_m"]) for s in result["segments"]]
    assert spans[0][0] == 0.0
    assert spans[-1][1] == 7.0
    # 分界里程 3.0 归后一段（共边段）
    edge_seg = next(s for s in result["segments"] if s["from_m"] == 3.0)
    assert (edge_seg["left_block"], edge_seg["right_block"]) == ("L", "M")


def test_crossing_blocks_splits_at_boundaries_with_same_id_both_sides():
    # 水平横穿，两端各伸出图外 2m
    result = locate(THREE, _route([(-12, 5), (17, 5)]))
    assert result["length_m"] == 29.0
    assert _ids(result["segments"]) == [
        (None, None),   # 图外
        ("L", "L"),     # 穿 L（宽 10）
        ("M", "M"),     # 穿 M（宽 5）
        ("R", "R"),     # 穿 R（宽 10）
        (None, None),   # 图外
    ]
    spans = [(s["from_m"], s["to_m"]) for s in result["segments"]]
    assert spans == [(0.0, 2.0), (2.0, 12.0), (12.0, 17.0), (17.0, 27.0), (27.0, 29.0)]


def test_off_map_side_is_blank_on_outer_boundary():
    # 沿外轮廓 x=-10 向北：图在路线右侧（东），左侧图外留空
    result = locate(THREE, _route([(-10, 2), (-10, 8)]))
    assert _ids(result["segments"]) == [(None, "L")]


def test_narrow_block_is_marked_not_skipped():
    # N 宽仅 0.02m：探针必须落在 N 内而不能跨过它落到 R
    narrow = _blocks([("L", (-10, 0)), ("N", (0, 0.02)), ("R", (0.02, 10))])
    result = locate(narrow, _route([(0, 0), (0, 10)]))
    assert _ids(result["segments"]) == [("L", "N")]
    result_right = locate(narrow, _route([(0.02, 0), (0.02, 10)]))
    assert _ids(result_right["segments"]) == [("N", "R")]


def test_four_way_junction_switches_pairs_at_crossing_point():
    grid = _blocks([
        ("BL", (0, 10, 0, 5)), ("BR", (10, 20, 0, 5)),
        ("TL", (0, 10, 5, 10)), ("TR", (10, 20, 5, 10)),
    ])
    result = locate(grid, _route([(2, 5), (18, 5)]))
    assert _ids(result["segments"]) == [("TL", "BL"), ("TR", "BR")]
    # 交汇点里程 8.0 归后一段
    assert result["segments"][1]["from_m"] == 8.0
    reverse = locate(grid, _route([(18, 5), (2, 5)]))
    assert _ids(reverse["segments"]) == [("BR", "TR"), ("BL", "TL")]


def test_adjacent_segments_with_same_ownership_are_merged():
    # 折点 (-5,5)->(-2,5)->(-1,5) 全程在 L 内，不应因路线折点产生多余分段
    result = locate(THREE, _route([(-8, 5), (-5, 5), (-2, 5), (-1, 5)]))
    assert len(result["segments"]) == 1
    assert result["length_m"] == 7.0


def test_consecutive_duplicate_points_are_collapsed():
    result = locate(THREE, _route([(0, 0), (0, 0), (0, 10), (0, 10)]))
    assert result["length_m"] == 10.0
    assert _ids(result["segments"]) == [("L", "M")]


def test_feature_wrapped_linestring_is_accepted():
    result = locate(THREE, _route([(0, 0), (0, 10)], feature=True))
    assert _ids(result["segments"]) == [("L", "M")]


def test_custom_block_id_field_is_used():
    blocks = _blocks([("L", (-10, 0)), ("M", (0, 5))], field="jie")
    result = locate(blocks, _route([(0, 0), (0, 10)]), block_id_field="jie")
    assert _ids(result["segments"]) == [("L", "M")]


def test_segments_cover_full_route_without_gap_or_overlap():
    result = locate(THREE, _route([(-12, 5), (17, 5)]))
    segments = result["segments"]
    assert segments[0]["from_m"] == 0.0
    assert segments[-1]["to_m"] == result["length_m"]
    for prev, nxt in zip(segments, segments[1:]):
        assert prev["to_m"] == nxt["from_m"]  # 半开区间首尾相接
        assert nxt["to_m"] > nxt["from_m"]     # 只保留正长度


def test_error_when_all_route_points_coincide():
    with pytest.raises(LocateInputError, match="没有有效线段"):
        locate(THREE, _route([(0, 0), (0, 0)]))


def test_error_when_route_has_single_point():
    with pytest.raises(LocateInputError, match="坐标点不足"):
        locate(THREE, _route([(0, 0)]))


def test_error_when_route_is_not_linestring():
    bad = {"type": "MultiLineString", "coordinates": [[[0, 0], [1, 1]]]}
    with pytest.raises(LocateInputError, match="LineString"):
        locate(THREE, bad)


def test_error_when_route_has_non_finite_coord():
    with pytest.raises(LocateInputError, match="非有限数值"):
        locate(THREE, _route([(float("nan"), 0), (1, 1)]))


def test_error_when_blocks_empty():
    with pytest.raises(LocateInputError, match="不能为空"):
        locate({"type": "FeatureCollection", "features": []}, _route([(0, 0), (1, 1)]))


def test_error_when_blocks_overlap():
    bad = _blocks([("A", (0, 10)), ("B", (0, 10))])
    with pytest.raises(LocateInputError, match="面积重叠"):
        locate(bad, _route([(1, 1), (9, 9)]))


def test_error_when_block_ring_not_closed():
    bad = {
        "type": "FeatureCollection",
        "features": [{
            "type": "Feature",
            "properties": {"block_id": "A"},
            "geometry": {"type": "Polygon", "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 1]]]},
        }],
    }
    with pytest.raises(LocateInputError, match="未闭合"):
        locate(bad, _route([(0.2, 0.2), (0.8, 0.8)]))
