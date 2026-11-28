"""BUGFIX-02 · 空ready埋雷案 — 红测争用：「清单置可播互斥」双会话。

争用段独立：两路（admin / writer 双会话）并发抢同一清单的置可播写锁。
口径：有锁则恰一路成功；败方 409 且正式态零改（标题/状态/条目/变更历史全不动）。
无锁则两路双成 —— 本测在未修时见红。
"""
from __future__ import annotations

import os
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
os.environ.setdefault("PYTHONPATH", str(ROOT / "backend"))

import playlists_svc  # noqa: E402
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


def _row(pid: int) -> dict:
    with connect() as conn:
        return dict(conn.execute("SELECT * FROM playlists WHERE id=?", (pid,)).fetchone())


def _patch_history(pid: int) -> list[dict]:
    with connect() as conn:
        return [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM change_history WHERE entity_kind='playlist' AND entity_id=? AND action='patch' ORDER BY id",
                (pid,),
            ).fetchall()
        ]


def _with_items(client, headers, code="pl_duel_ready") -> int:
    r = client.post(
        "/api/playlists",
        headers=headers,
        json={"code": code, "title": "双会话争用清单", "status": "draft"},
    )
    assert r.status_code == 200, r.text
    pid = r.json()["id"]
    assets = client.get("/api/assets", headers=headers).json()["items"]
    asset = next(a for a in assets if a["status"] == "ready")
    r = client.post(
        f"/api/playlists/{pid}/items",
        headers=headers,
        json={"asset_id": asset["id"], "seq": 1, "dwell_sec": 10},
    )
    assert r.status_code == 200, r.text
    return pid


def duel_ready_count_pack(client, headers_a, headers_b, pid, title_a, title_b, stall=0.4):
    """并发双请求挂载点：双会话同时 PATCH 置可播。

    给 acquire 注入临界区停滞，保证两路真实重叠；否则先到先完成无法辨锁。
    返回 [(status_code, json), (status_code, json)] 与胜者标题。
    """
    original_acquire = getattr(playlists_svc, "acquire", None)
    had_acquire = hasattr(playlists_svc, "acquire")
    started = {}

    def slow_acquire(lock_key: str, holder: str, ttl_sec: int = 20):
        if original_acquire is not None:
            original_acquire(lock_key, holder, ttl_sec)
        if lock_key.startswith("playlist:"):
            started.setdefault(lock_key, []).append(holder)
            time.sleep(stall)

    playlists_svc.acquire = slow_acquire
    barrier = threading.Barrier(2)
    out: dict[str, tuple[int, dict]] = {}

    def fire(key, hdr, title):
        barrier.wait(timeout=10)
        r = client.patch(
            f"/api/playlists/{pid}",
            headers=hdr,
            json={"status": "ready", "title": title, "transition": "fade"},
        )
        out[key] = (r.status_code, r.json() if r.content else {})

    try:
        threads = [
            threading.Thread(target=fire, args=("a", headers_a, title_a)),
            threading.Thread(target=fire, args=("b", headers_b, title_b)),
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)
    finally:
        if had_acquire:
            playlists_svc.acquire = original_acquire
        else:
            del playlists_svc.acquire
    return out, started


def test_duel_two_sessions_set_ready_exactly_one_wins(client):
    """双会话抢置可播：恰一路成功，败方零正式改，不得无锁双成。"""
    admin = _login(client, "admin", "admin123")
    writer = _login(client, "writer", "writer123")
    pid = _with_items(client, admin)
    hist_before = len(_patch_history(pid))

    out, started = duel_ready_count_pack(
        client, admin, writer, pid, "甲会话置可播", "乙会话置可播"
    )

    codes = sorted(code for code, _ in out.values())
    assert codes == [200, 409], f"双会话恰应一成一败，实际 {codes}（无锁双成即红）"
    winner_body = out["a"][1] if out["a"][0] == 200 else out["b"][1]
    assert winner_body.get("ok") is True

    row = _row(pid)
    assert row["status"] == "ready"
    assert row["title"] in ("甲会话置可播", "乙会话置可播"), "正式标题须来自唯一胜方"
    hist = _patch_history(pid)
    assert len(hist) == hist_before + 1, "败方禁伪造变更历史；胜方恰记一条"
    assert started, "两路都应真实触及置可播互斥锁"

    # 败方零正式改：败方给出的标题绝不能落在正式态
    loser_title = (
        "乙会话置可播"
        if out["a"][0] == 200
        else "甲会话置可播"
    )
    assert row["title"] != loser_title


def test_duel_on_empty_playlist_both_sessions_rejected(client):
    """零条目清单双会话抢置可播：两路皆拒，正式态与历史零增。"""
    admin = _login(client, "admin", "admin123")
    writer = _login(client, "writer", "writer123")
    r = client.post(
        "/api/playlists",
        headers=admin,
        json={"code": "pl_duel_empty", "title": "争用空清单", "status": "draft"},
    )
    pid = r.json()["id"]
    hist_before = len(_patch_history(pid))

    out, _ = duel_ready_count_pack(client, admin, writer, pid, "空甲", "空乙", stall=0.2)

    assert [code for code, _ in out.values()] == [409, 409], out
    row = _row(pid)
    assert row["status"] == "draft"
    assert row["title"] == "争用空清单"
    assert _patch_history(pid) == [], "拒写不得落变更历史"
    with connect() as conn:
        held = conn.execute(
            "SELECT COUNT(*) c FROM write_locks WHERE lock_key=?", (f"playlist:{pid}",)
        ).fetchone()["c"]
    assert held == 0, "败方与胜方都应释放置可播锁"
