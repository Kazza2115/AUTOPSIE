"""Tests de l'API locale FastAPI (autopsie/api/server.py).

Une connexion SQLite ``:memory:`` ne se partage pas entre threads (et le
TestClient exécute les endpoints dans un threadpool) → base FICHIER dans
``tmp_path``, peuplée via ``autopsie.db`` avec des modèles construits à la
main.
"""
from __future__ import annotations

import sys

import pytest
from fastapi.testclient import TestClient

from autopsie import db
from autopsie.api import create_app
from autopsie.constants import (
    TAG_DIVE,
    TAG_FIGHT_SANS_ENJEU,
    TAG_MISPLAY,
    TAG_OVERSTAY,
    TARGET_CS_MIN,
    TARGET_KP,
    TARGET_MAX_DEATHS,
)
from autopsie.models import Death, MatchSummary, TagProposal

MATCH_ID = "EUW1_1001"


def _match() -> MatchSummary:
    return MatchSummary(
        match_id=MATCH_ID, game_creation_ms=1755600000000, patch="16.16",
        champion="Vayne", win=True, duration_s=1800, kills=7, deaths=3,
        assists=8, cs=210, cs_min=7.0, kp=0.6, dmg_share=0.31,
        vision_score=32, gold=13500, role="BOTTOM", team_id=100,
        participant_id=4,
    )


def _deaths() -> list[Death]:
    d1 = Death(
        match_id=MATCH_ID, death_index=1, game_ts_ms=360000, x=10300, y=1100,
        killer_champion="Jinx", assist_champions=["Leona"], n_killers=2,
        gold_diff_at_minute=350, dist_closest_ally=420.0,
        closest_ally_champion="Thresh",
        damage_summary={"total": 1270, "physical": 820, "magic": 450,
                        "true": 0,
                        "par_source": [{"name": "Jinx", "total": 820},
                                       {"name": "Leona", "total": 450}]},
        tags_proposed=[TagProposal(TAG_DIVE, 0.8, "R4",
                                   "2 tueurs à 310 u de sa tour")],
    )
    d2 = Death(
        match_id=MATCH_ID, death_index=2, game_ts_ms=1260000, x=7400, y=7600,
        killer_champion="LeeSin", n_killers=1, gold_diff_at_minute=-500,
        dist_closest_ally=4410.0, closest_ally_champion="Ornn",
        tags_proposed=[TagProposal(TAG_FIGHT_SANS_ENJEU, 0.7, "R1",
                                   "allié le + proche à 4410 u"),
                       TagProposal(TAG_OVERSTAY, 0.5, "R5", "lane profonde")],
    )
    d3 = Death(  # aucun tag proposé (teamfight → manuel / M7)
        match_id=MATCH_ID, death_index=3, game_ts_ms=1680000, x=7000, y=7800,
        killer_champion="Darius", assist_champions=["LeeSin", "Syndra"],
        n_killers=3,
    )
    return [d1, d2, d3]


@pytest.fixture()
def api(tmp_path):
    """(client, db_path, ids des morts) sur une base fichier peuplée."""
    db_path = tmp_path / "autopsie.sqlite3"
    conn = db.connect(db_path)
    db.upsert_match(conn, _match())
    db.replace_deaths(conn, MATCH_ID, _deaths())
    ids = [d.id for d in db.list_deaths(conn, MATCH_ID)]
    conn.close()
    return TestClient(create_app(db_path)), db_path, ids


# ---------------------------------------------------------------------------
# Lecture
# ---------------------------------------------------------------------------

def test_list_matches(api):
    client, _, _ = api
    r = client.get("/api/matches")
    assert r.status_code == 200
    data = r.json()
    assert len(data) == 1
    assert data[0]["match_id"] == MATCH_ID
    assert data[0]["champion"] == "Vayne"
    assert data[0]["win"] is True


def test_get_match_with_deaths(api):
    client, _, _ = api
    r = client.get(f"/api/matches/{MATCH_ID}")
    assert r.status_code == 200
    data = r.json()
    assert data["match"]["match_id"] == MATCH_ID
    assert [d["death_index"] for d in data["deaths"]] == [1, 2, 3]
    # dataclasses imbriquées sérialisées via asdict
    tags = data["deaths"][0]["tags_proposed"]
    assert tags[0]["tag"] == TAG_DIVE and tags[0]["confidence"] == 0.8
    assert data["deaths"][0]["damage_summary"]["total"] == 1270
    assert data["deaths"][2]["tags_proposed"] == []


def test_get_match_404(api):
    client, _, _ = api
    assert client.get("/api/matches/EUW1_INCONNU").status_code == 404


def test_list_deaths(api):
    client, _, _ = api
    r = client.get("/api/deaths")
    assert r.status_code == 200
    data = r.json()
    assert len(data) == 3
    assert {d["match_id"] for d in data} == {MATCH_ID}


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------

def _corrections(db_path):
    conn = db.connect(db_path)
    try:
        return conn.execute(
            "SELECT tag_proposed, tag_validated FROM corrections"
        ).fetchall()
    finally:
        conn.close()


def test_validate_same_tag_no_correction(api):
    client, db_path, ids = api
    r = client.post(f"/api/deaths/{ids[0]}/validate", json={"tag": TAG_DIVE})
    assert r.status_code == 200
    assert r.json()["tag_validated"] == TAG_DIVE
    assert _corrections(db_path) == []   # tag de tête confirmé → pas de correction


def test_validate_other_tag_logs_correction(api):
    client, db_path, ids = api
    r = client.post(f"/api/deaths/{ids[1]}/validate",
                    json={"tag": TAG_MISPLAY, "note": "flash raté"})
    assert r.status_code == 200
    body = r.json()
    assert body["tag_validated"] == TAG_MISPLAY
    assert body["note"] == "flash raté"
    rows = _corrections(db_path)
    assert len(rows) == 1
    assert rows[0]["tag_proposed"] == TAG_FIGHT_SANS_ENJEU  # tag de tête
    assert rows[0]["tag_validated"] == TAG_MISPLAY


def test_validate_unknown_death_404(api):
    client, _, _ = api
    r = client.post("/api/deaths/99999/validate", json={"tag": TAG_DIVE})
    assert r.status_code == 404


def test_validate_unknown_tag_422(api):
    client, db_path, ids = api
    r = client.post(f"/api/deaths/{ids[0]}/validate", json={"tag": "Pas un tag"})
    assert r.status_code == 422
    assert _corrections(db_path) == []


# ---------------------------------------------------------------------------
# Stats + heatmap
# ---------------------------------------------------------------------------

def test_stats(api):
    client, _, _ = api
    r = client.get("/api/stats")
    assert r.status_code == 200
    data = r.json()
    assert data["kpi"]["n_matches"] == 1
    assert data["kpi"]["avg_deaths"] == 3
    assert data["kpi"]["avg_cs_min"] == 7.0
    # tag de tête compté quand pas de tag validé ; mort sans tag ignorée
    assert data["tag_counts"] == {TAG_DIVE: 1, TAG_FIGHT_SANS_ENJEU: 1}
    assert data["targets"] == {"max_deaths": TARGET_MAX_DEATHS,
                               "cs_min": TARGET_CS_MIN, "kp": TARGET_KP}


def test_heatmap_png(api):
    client, _, _ = api
    r = client.get("/api/images/heatmap")
    assert r.status_code == 200
    assert r.headers["content-type"] == "image/png"
    assert r.content[:8] == b"\x89PNG\r\n\x1a\n"


def test_heatmap_503_sans_mapping(api, monkeypatch):
    client, _, _ = api
    # None dans sys.modules → l'import paresseux lève ImportError
    monkeypatch.setitem(sys.modules, "autopsie.mapping", None)
    assert client.get("/api/images/heatmap").status_code == 503
