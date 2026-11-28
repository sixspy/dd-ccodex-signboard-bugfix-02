"""BUGFIX-02 · 空ready埋雷案 — 红测乙：发布不得把空 ready 清单当成可引用假绿。

口径（乙路）：零条目意图改走影子可播草稿区；清单正式态栏零改，待补条目升正。
无论甲乙，空 ready 清单都不得被引用成正式发布、不得让求值假绿。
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


def _official_for_screen(screen_id: int) -> dict | None:
    with connect() as conn:
        row = conn.execute(
            "SELECT * FROM publications WHERE screen_id=? AND official=1", (screen_id,)
        ).fetchone()
    return dict(row) if row else None


def _official_count() -> int:
    with connect() as conn:
        return conn.execute(
            "SELECT COUNT(*) c FROM publications WHERE official=1 AND status='published'"
        ).fetchone()["c"]


def test_publish_rejects_empty_ready_playlist(client):
    """甲：直接把空 ready 清单发布上屏必须被拒，正式区零增。"""
    h = _login(client)
    screens = client.get("/api/screens", headers=h).json()["items"]
    screen = next(s for s in screens if s["code"] == "scr_lobby_side")
    playlists = client.get("/api/playlists", headers=h).json()["items"]
    empty = next(p for p in playlists if p["code"] == "pl_legacy_empty")
    windows = client.get("/api/windows", headers=h).json()["items"]
    win = next(w for w in windows if w["code"] == "win_workday")
    before = _official_count()

    r = client.post(
        "/api/publish/official",
        headers=h,
        json={
            "screen_id": screen["id"],
            "playlist_id": empty["id"],
            "window_id": win["id"],
            "summary": "空清单发布验红",
        },
    )

    assert r.status_code == 409, f"空 ready 清单禁止发正式，实际 {r.status_code}: {r.text}"
    assert _official_count() == before, "被拒发布不得在正式区留痕"
    assert _official_for_screen(screen["id"]) is None


def test_publish_shadow_rejects_empty_ready_playlist(client):
    """乙：空 ready 清单连影子草案都不得落（零条目意图不得被引用）。"""
    h = _login(client)
    screens = client.get("/api/screens", headers=h).json()["items"]
    screen = next(s for s in screens if s["code"] == "scr_lobby_side")
    playlists = client.get("/api/playlists", headers=h).json()["items"]
    empty = next(p for p in playlists if p["code"] == "pl_legacy_empty")
    windows = client.get("/api/windows", headers=h).json()["items"]
    win = next(w for w in windows if w["code"] == "win_workday")

    r = client.post(
        "/api/publish/shadow",
        headers=h,
        json={
            "screen_id": screen["id"],
            "playlist_id": empty["id"],
            "window_id": win["id"],
            "summary": "空清单影子验红",
        },
    )
    assert r.status_code == 409, f"空 ready 清单禁止写影子，实际 {r.status_code}: {r.text}"
    with connect() as conn:
        n = conn.execute("SELECT COUNT(*) c FROM publish_shadows").fetchone()["c"]
    assert n == 0


def test_promote_shadow_with_emptied_playlist_rejected(client):
    """乙升正：影子写时清单有条目、升正前被清空，升正仍须拒，正式区零改。"""
    h = _login(client)
    screens = client.get("/api/screens", headers=h).json()["items"]
    screen = next(s for s in screens if s["code"] == "scr_lobby_side")
    windows = client.get("/api/windows", headers=h).json()["items"]
    win = next(w for w in windows if w["code"] == "win_workday")
    # 自建清单
    r = client.post(
        "/api/playlists",
        headers=h,
        json={"code": "pl_shadow_drain", "title": "影子待清空清单", "status": "draft"},
    )
    pid = r.json()["id"]
    assets = client.get("/api/assets", headers=h).json()["items"]
    asset = next(a for a in assets if a["status"] == "ready")
    client.post(
        f"/api/playlists/{pid}/items", headers=h, json={"asset_id": asset["id"], "seq": 1}
    )
    client.patch(f"/api/playlists/{pid}", headers=h, json={"status": "ready"})
    sh = client.post(
        "/api/publish/shadow",
        headers=h,
        json={
            "screen_id": screen["id"],
            "playlist_id": pid,
            "window_id": win["id"],
            "summary": "影子先写",
        },
    )
    assert sh.status_code == 200, sh.text
    sid = sh.json()["id"]
    # 升正前掏空清单（模拟零条目意图）
    with connect() as conn:
        conn.execute("DELETE FROM playlist_items WHERE playlist_id=?", (pid,))
        conn.commit()
    before = _official_count()

    pr = client.post(f"/api/publish/shadow/{sid}/promote", headers=h, json={})
    assert pr.status_code == 409, f"空清单影子升正必须拒绝，实际 {pr.status_code}: {pr.text}"
    assert _official_count() == before, "被拒升正不得改正式区"
    assert _official_for_screen(screen["id"]) is None
    with connect() as conn:
        st = conn.execute("SELECT status FROM publish_shadows WHERE id=?", (sid,)).fetchone()["status"]
    assert st == "open", "被拒升正后影子须保持待升正"


def test_evaluate_does_not_go_green_on_empty_ready_screen(client):
    """发布引用后求值空转：空 ready 清单不得让在线求值返回可播清单假绿。"""
    h = _login(client)
    screens = client.get("/api/screens", headers=h).json()["items"]
    screen = next(s for s in screens if s["code"] == "scr_lobby_side")
    playlists = client.get("/api/playlists", headers=h).json()["items"]
    empty = next(p for p in playlists if p["code"] == "pl_legacy_empty")
    windows = client.get("/api/windows", headers=h).json()["items"]
    win = next(w for w in windows if w["code"] == "win_workday")
    # 模拟历史脏数据：绕过接口直接落一条引用空清单的正式发布
    with connect() as conn:
        conn.execute(
            "INSERT INTO publications(screen_id,playlist_id,window_id,layout_id,version,summary,status,official,published_at,published_by) "
            "VALUES(?,?,?,?,?,?,?,?,?,?)",
            (screen["id"], empty["id"], win["id"], None, 1, "脏数据空引用", "published", 1, 0.0, "admin"),
        )
        conn.commit()

    ev = client.post(
        "/api/evaluate/screen",
        headers=h,
        json={"screen_id": screen["id"], "now_hm": "10:00", "weekday": "1"},
    )
    assert ev.status_code == 200, ev.text
    body = ev.json()
    assert body.get("source") != "publication" or not (body.get("play") or {}).get("items"), (
        f"空清单不得求值出可播列表假绿: {body}"
    )
    play = body.get("play")
    assert not play or not play.get("items"), f"求值 play 不得含条目: {body}"
    assert body.get("reason"), "空引用须给出不可播原因，不得空转假绿"


def test_dashboard_counts_do_not_inflate_with_empty_ready(client):
    """总览页假绿：空 ready 清单不得被并入正式发布齐套计数。"""
    h = _login(client)
    d = client.get("/api/dashboard", headers=h).json()
    with connect() as conn:
        real_pubs = conn.execute(
            "SELECT COUNT(*) c FROM publications WHERE official=1 AND status='published'"
        ).fetchone()["c"]
        empty_ready = conn.execute(
            """SELECT COUNT(*) c FROM playlists p WHERE p.status='ready'
               AND NOT EXISTS(SELECT 1 FROM playlist_items i WHERE i.playlist_id=p.id)"""
        ).fetchone()["c"]
    assert empty_ready >= 1, "夹具应含零条目 ready 清单"
    assert d["official_publications"] == real_pubs, (
        f"正式发布计数被空 ready 清单灌水: got {d['official_publications']} want {real_pubs}"
    )
    assert d.get("playable_playlists", 0) >= 1
