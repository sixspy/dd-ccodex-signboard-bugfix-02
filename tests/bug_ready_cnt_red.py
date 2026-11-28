"""BUGFIX-02 · 空ready埋雷案 — 红测甲：清单置可播须校验条目数。

口径（甲路）：零条目置可播 = 整笔拒写，正式状态零增。
零条目不得 ready；有条目后才可。
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
os.environ.setdefault("PYTHONPATH", str(ROOT / "backend"))

from app import app  # noqa: E402
from db import connect, init_db  # noqa: E402


@pytest.fixture(autouse=True)
def _fresh_db(tmp_path, monkeypatch):
    db = tmp_path / "app.db"
    monkeypatch.setattr("db.DB_PATH", db)
    monkeypatch.setattr("db.DATA", tmp_path)
    init_db()
    yield


@pytest.fixture()
def client():
    with TestClient(app) as c:
        yield c


def _login(client, username="admin", password="admin123"):
    r = client.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def _pl_row(playlist_id: int) -> dict:
    with connect() as conn:
        row = conn.execute("SELECT * FROM playlists WHERE id=?", (playlist_id,)).fetchone()
    assert row is not None
    return dict(row)


def _item_count(playlist_id: int) -> int:
    with connect() as conn:
        return conn.execute(
            "SELECT COUNT(*) c FROM playlist_items WHERE playlist_id=?", (playlist_id,)
        ).fetchone()["c"]


def _patch_history_count(playlist_id: int) -> int:
    with connect() as conn:
        return conn.execute(
            "SELECT COUNT(*) c FROM change_history "
            "WHERE entity_kind='playlist' AND entity_id=? AND action='patch'",
            (playlist_id,),
        ).fetchone()["c"]


def _make_empty_playlist(client, headers, code="pl_empty_new", title="空清单验红") -> int:
    r = client.post(
        "/api/playlists",
        headers=headers,
        json={"code": code, "title": title, "status": "draft", "transition": "cut"},
    )
    assert r.status_code == 200, r.text
    return r.json()["id"]


def test_empty_playlist_set_ready_is_rejected_wholesale(client):
    """零条目置可播：整笔拒写，title/transition/status 全部不动，且不落变更历史。"""
    h = _login(client)
    pid = _make_empty_playlist(client, h)
    assert _item_count(pid) == 0
    hist_before = _patch_history_count(pid)

    r = client.patch(
        f"/api/playlists/{pid}",
        headers=h,
        json={"status": "ready", "title": "零条目改可播", "transition": "fade"},
    )

    assert r.status_code == 409, f"零条目置可播必须拒绝，实际 {r.status_code}: {r.text}"
    row = _pl_row(pid)
    assert row["status"] == "draft", "被拒的置可播不得留下 ready 正式态"
    assert row["title"] == "空清单验红", "整笔拒写：标题不得被改"
    assert row["transition"] == "cut", "整笔拒写：过渡不得被改"
    assert _patch_history_count(pid) == hist_before, "被拒写不得伪造变更历史"


def test_seeded_zero_item_ready_fixture_cannot_be_reaffirmed_ready(client):
    """夹具「零条目清单仍置 ready」：再次断言可播仍须整笔拒写。"""
    h = _login(client)
    with connect() as conn:
        row = conn.execute("SELECT id FROM playlists WHERE code='pl_legacy_empty'").fetchone()
    assert row is not None, "缺少零条目 ready 夹具"
    pid = row["id"]
    assert _pl_row(pid)["status"] == "ready"
    assert _item_count(pid) == 0
    hist_before = _patch_history_count(pid)

    r = client.patch(
        f"/api/playlists/{pid}",
        headers=h,
        json={"status": "ready", "title": "遗留空清单改名", "transition": "slide_left"},
    )

    assert r.status_code == 409, f"零条目清单不得再被确认为可播，实际 {r.status_code}: {r.text}"
    row = _pl_row(pid)
    assert row["title"] == "零条目遗留清单"
    assert row["transition"] == "cut"
    assert _patch_history_count(pid) == hist_before


def test_playlist_becomes_ready_only_after_item_added(client):
    """有条目后才可：加一条正式素材即可置可播并落一条变更历史。"""
    h = _login(client)
    pid = _make_empty_playlist(client, h, code="pl_empty_ok", title="补条目后置可播")
    assets = client.get("/api/assets", headers=h).json()["items"]
    asset = next(a for a in assets if a["status"] == "ready")
    r = client.post(
        f"/api/playlists/{pid}/items",
        headers=h,
        json={"asset_id": asset["id"], "seq": 1, "dwell_sec": 10},
    )
    assert r.status_code == 200, r.text
    assert _item_count(pid) == 1

    r = client.patch(f"/api/playlists/{pid}", headers=h, json={"status": "ready"})
    assert r.status_code == 200, r.text
    row = _pl_row(pid)
    assert row["status"] == "ready"
    assert _patch_history_count(pid) == 1


def test_playlist_list_exposes_playable_truth(client):
    """清单页据实：零条目 ready 清单不得显示为可播（服务端口径，非仅改角标）。"""
    h = _login(client)
    items = client.get("/api/playlists", headers=h).json()["items"]
    legacy = next(p for p in items if p["code"] == "pl_legacy_empty")
    assert legacy["item_count"] == 0
    assert legacy.get("playable") is False, "零条目 ready 清单必须标记为不可播"

    normal = next(p for p in items if p["code"] == "pl_lobby_day")
    assert normal["item_count"] >= 1
    assert normal.get("playable") is True
