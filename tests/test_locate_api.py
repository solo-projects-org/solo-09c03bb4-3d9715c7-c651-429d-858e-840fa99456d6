"""/locate FastAPI 接口测试。"""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.main import app

from .test_locate import THREE, _blocks, _route

client = TestClient(app)


def test_locate_returns_200_segments():
    resp = client.post("/locate", json={"blocks": THREE, "route": _route([(0, 0), (0, 10)])})
    assert resp.status_code == 200
    body = resp.json()
    assert body["units"] == "meters"
    assert body["length_m"] == 10.0
    assert body["segments"] == [{
        "from_m": 0.0, "to_m": 10.0,
        "left_block": "L", "right_block": "M",
    }]


def test_locate_backtracking_end_to_end():
    payload = {"blocks": THREE, "route": _route([(0, 0), (0, 6), (0, 0)])}
    resp = client.post("/locate", json=payload)
    assert resp.status_code == 200
    segments = resp.json()["segments"]
    assert [(s["left_block"], s["right_block"]) for s in segments] == [
        ("L", "M"), ("M", "L"),
    ]
    assert [(s["from_m"], s["to_m"]) for s in segments] == [(0.0, 6.0), (6.0, 12.0)]


def test_locate_crossing_blocks_end_to_end():
    resp = client.post(
        "/locate", json={"blocks": THREE, "route": _route([(-12, 5), (17, 5)])}
    )
    assert resp.status_code == 200
    segments = resp.json()["segments"]
    assert segments[0]["left_block"] is None and segments[0]["right_block"] is None
    assert [(s["left_block"], s["right_block"]) for s in segments[1:4]] == [
        ("L", "L"), ("M", "M"), ("R", "R"),
    ]
    assert segments[-1]["left_block"] is None


def test_locate_accepts_feature_wrapped_route_and_custom_id_field():
    blocks = _blocks([("L", (-10, 0)), ("M", (0, 5))], field="jie")
    payload = {
        "blocks": blocks,
        "route": _route([(0, 0), (0, 10)], feature=True),
        "block_id_field": "jie",
    }
    resp = client.post("/locate", json=payload)
    assert resp.status_code == 200
    assert [(s["left_block"], s["right_block"]) for s in resp.json()["segments"]] == [
        ("L", "M"),
    ]


def test_locate_invalid_route_returns_422_with_reason():
    resp = client.post("/locate", json={"blocks": THREE, "route": _route([(0, 0), (0, 0)])})
    assert resp.status_code == 422
    assert "error" in resp.json() and "没有有效线段" in resp.json()["error"]


def test_locate_invalid_blocks_returns_422():
    bad = {"type": "FeatureCollection", "features": []}
    resp = client.post("/locate", json={"blocks": bad, "route": _route([(0, 0), (1, 1)])})
    assert resp.status_code == 422
    assert "不能为空" in resp.json()["error"]


def test_locate_unknown_field_rejected():
    resp = client.post(
        "/locate",
        json={"blocks": THREE, "route": _route([(0, 0), (1, 1)]), "bogus": 1},
    )
    assert resp.status_code == 422


def test_locate_missing_required_field_rejected():
    resp = client.post("/locate", json={"blocks": THREE})
    assert resp.status_code == 422
