"""Test d'intégration bout-en-bout (ARCHITECTURE.md §Tests, phase intégration).

``demo_game()`` → ``pipeline.process_match`` sur une base FICHIER temporaire
(le TestClient FastAPI exécute les endpoints dans un threadpool : pas de
``:memory:``), puis vérification de TOUTE la chaîne : base peuplée, tags de
tête == ``DEMO_EXPECTED_TAGS``, rapports Markdown non vides, images PNG
valides (PIL), API locale sur la même base (lecture + validation → table
``corrections``), et cohérence de ``db.tag_counts`` / ``db.kpi_summary``.

Les tests partagent une fixture de module et s'exécutent DANS L'ORDRE DU
FICHIER : la validation via l'API (qui mute la base) arrive après les
vérifications de l'état initial.
"""
from __future__ import annotations

import io
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from autopsie import db, pipeline, report
from autopsie.api import create_app
from autopsie.config import Settings
from autopsie.constants import ALL_TAGS, TAG_DIVE, TAG_MISPLAY
from tests.factories import DEMO_EXPECTED_TAGS, DEMO_MATCH_ID, demo_game

N_DEMO_DEATHS = 6


# ---------------------------------------------------------------------------
# Fixture : toute la chaîne, une fois pour le module
# ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def env(tmp_path_factory):
    """Base tmp + pipeline complet + rapports + client API sur la même base."""
    root = tmp_path_factory.mktemp("e2e")
    settings = Settings(
        db_path=root / "data" / "autopsie.sqlite3",
        assets_dir=root / "assets",     # vide → fond schématique
        out_dir=root / "out",
    )
    conn = db.connect(settings.db_path)
    match_dto, timeline_dto = demo_game()
    match = pipeline.process_match(conn, settings, match_dto, timeline_dto)
    match_report = report.build_match_report(conn, settings, match.match_id)
    global_report = report.build_global_report(conn, settings)
    client = TestClient(create_app(settings.db_path, settings))
    yield SimpleNamespace(
        conn=conn, settings=settings, match=match,
        match_report=match_report, global_report=global_report,
        client=client, dtos=(match_dto, timeline_dto),
    )
    conn.close()


def _head_tag(death) -> str | None:
    return death.tags_proposed[0].tag if death.tags_proposed else None


# ---------------------------------------------------------------------------
# 1. Base peuplée : match, morts, frames, événements
# ---------------------------------------------------------------------------

def test_match_summary_and_db_row(env):
    m = env.match
    assert m.match_id == DEMO_MATCH_ID
    assert m.champion == "Vayne"
    assert m.win is True
    assert m.deaths == N_DEMO_DEATHS
    assert m.patch == "16.16"
    assert m.duration_s == 1800
    assert m.cs == 210
    assert m.cs_min == pytest.approx(7.0)
    assert m.kp == pytest.approx(0.6)

    matches = db.list_matches(env.conn)
    assert len(matches) == 1
    stored = db.get_match(env.conn, DEMO_MATCH_ID)
    assert stored is not None
    assert stored == m


def test_deaths_head_tags_match_ground_truth(env):
    """Le tag de tête de chaque mort == DEMO_EXPECTED_TAGS (obligatoire)."""
    deaths = db.list_deaths(env.conn, DEMO_MATCH_ID)
    assert len(deaths) == N_DEMO_DEATHS
    assert [d.death_index for d in deaths] == list(range(1, N_DEMO_DEATHS + 1))
    # Ordre chronologique
    assert [d.game_ts_ms for d in deaths] == sorted(d.game_ts_ms for d in deaths)

    got = {d.death_index: _head_tag(d) for d in deaths}
    assert got == DEMO_EXPECTED_TAGS

    # Tags triés par confiance décroissante, tous connus
    for d in deaths:
        confs = [t.confidence for t in d.tags_proposed]
        assert confs == sorted(confs, reverse=True)
        assert all(t.tag in ALL_TAGS for t in d.tags_proposed)


def test_deaths_are_context_enriched(env):
    """Contexte chiffré présent : tueur, dégâts, or, allié le plus proche."""
    deaths = db.list_deaths(env.conn, DEMO_MATCH_ID)
    for d in deaths:
        assert d.killer_champion is not None       # aucune exécution en démo
        assert d.damage_summary is not None
        assert d.damage_summary["total"] > 0
        assert d.damage_summary["par_source"]
        assert d.dist_closest_ally is not None
        assert d.closest_ally_champion is not None
        assert d.gold_diff_at_minute is not None
    d1 = deaths[0]  # D1 : dive bot, support Thresh à ~361 u
    assert d1.n_killers == 2
    assert d1.closest_ally_champion == "Thresh"
    assert d1.dist_closest_ally == pytest.approx(360.6, abs=1.0)
    assert d1.damage_summary["total"] == 1270


def test_frames_and_events_populated(env):
    conn = env.conn
    frames = db.frames_for(conn, DEMO_MATCH_ID)
    assert len(frames) == 31                       # minutes 0..30
    assert [f.minute for f in frames] == list(range(31))
    assert frames[-1].total_gold > frames[0].total_gold
    assert frames[-1].team_gold_diff > 0           # équipe bleue devant en fin

    assert len(db.kill_events_for(conn, DEMO_MATCH_ID)) == 11
    assert len(db.objective_events_for(conn, DEMO_MATCH_ID)) == 4
    wards = db.ward_events_for(conn, DEMO_MATCH_ID)
    assert len(wards) == 6
    assert sum(1 for w in wards if w.event_type == "PLACED") == 5
    placed = [w for w in wards if w.event_type == "PLACED"]
    assert all(w.x is not None and w.y is not None for w in placed)
    assert len(db.building_events_for(conn, DEMO_MATCH_ID)) == 2


# ---------------------------------------------------------------------------
# 2. Rapports et images
# ---------------------------------------------------------------------------

def _assert_valid_png(path, size=512):
    with Image.open(path) as img:
        img.verify()
    with Image.open(path) as img:
        assert img.format == "PNG"
        assert img.size == (size, size)


def test_match_images_written(env):
    match_dir = env.settings.out_dir / DEMO_MATCH_ID
    _assert_valid_png(match_dir / pipeline.MATCH_MAP_NAME)
    for i in range(1, N_DEMO_DEATHS + 1):
        _assert_valid_png(match_dir / f"mort_{i}.png")


def test_match_report_written_and_readable(env):
    path = env.match_report
    assert path == env.settings.out_dir / DEMO_MATCH_ID / "autopsie.md"
    text = path.read_text(encoding="utf-8")
    assert len(text) > 500
    assert DEMO_MATCH_ID in text
    assert "Vayne" in text
    for i in range(1, N_DEMO_DEATHS + 1):
        assert f"### Mort {i}" in text
    # Chaque tag de tête attendu apparaît dans le rapport
    for tag in DEMO_EXPECTED_TAGS.values():
        if tag:
            assert tag in text


def test_global_report_and_heatmap(env):
    path = env.global_report
    assert path == env.settings.out_dir / report.GLOBAL_REPORT_NAME
    text = path.read_text(encoding="utf-8")
    assert len(text) > 200
    assert "1 partie(s) analysée(s)." in text
    assert "KPI vs cibles" in text
    assert "Distribution des tags" in text
    assert DEMO_MATCH_ID in text
    _assert_valid_png(env.settings.out_dir / report.HEATMAP_NAME)


# ---------------------------------------------------------------------------
# 3. API locale sur la même base
# ---------------------------------------------------------------------------

def test_api_matches(env):
    r = env.client.get("/api/matches")
    assert r.status_code == 200
    payload = r.json()
    assert len(payload) == 1
    assert payload[0]["match_id"] == DEMO_MATCH_ID
    assert payload[0]["deaths"] == N_DEMO_DEATHS

    r = env.client.get(f"/api/matches/{DEMO_MATCH_ID}")
    assert r.status_code == 200
    detail = r.json()
    assert detail["match"]["champion"] == "Vayne"
    assert len(detail["deaths"]) == N_DEMO_DEATHS
    assert env.client.get("/api/matches/EUW1_INCONNU").status_code == 404


def test_api_stats_coherent_with_db(env):
    r = env.client.get("/api/stats")
    assert r.status_code == 200
    stats = r.json()
    kpi = stats["kpi"]
    assert kpi["n_matches"] == 1
    assert kpi["avg_deaths"] == pytest.approx(N_DEMO_DEATHS)
    assert kpi["avg_cs_min"] == pytest.approx(env.match.cs_min)
    assert stats["tag_counts"] == db.tag_counts(env.conn)
    assert stats["targets"] == {"max_deaths": 5, "cs_min": 7.3, "kp": 0.55}


def test_api_heatmap_streams_valid_png(env):
    r = env.client.get("/api/images/heatmap")
    assert r.status_code == 200
    assert r.headers["content-type"] == "image/png"
    with Image.open(io.BytesIO(r.content)) as img:
        assert img.format == "PNG"


def test_api_validate_logs_correction(env):
    """POST validate : désaccord avec le tag de tête → ligne ``corrections``."""
    conn, client = env.conn, env.client
    deaths = db.list_deaths(conn, DEMO_MATCH_ID)
    d6 = deaths[5]                                 # aucun tag proposé (D6)
    assert not d6.tags_proposed

    r = client.post(f"/api/deaths/{d6.id}/validate",
                    json={"tag": TAG_MISPLAY, "note": "teamfight perdu"})
    assert r.status_code == 200
    body = r.json()
    assert body["tag_validated"] == TAG_MISPLAY
    assert body["note"] == "teamfight perdu"

    rows = conn.execute(
        "SELECT tag_proposed, tag_validated FROM corrections WHERE death_id = ?",
        (d6.id,)).fetchall()
    assert len(rows) == 1
    assert rows[0]["tag_proposed"] is None         # rien n'était proposé
    assert rows[0]["tag_validated"] == TAG_MISPLAY

    # Accord avec le tag de tête (D1 → Dive) : validé mais PAS de correction
    d1 = deaths[0]
    r = client.post(f"/api/deaths/{d1.id}/validate", json={"tag": TAG_DIVE})
    assert r.status_code == 200
    assert r.json()["tag_validated"] == TAG_DIVE
    n_corrections = conn.execute("SELECT COUNT(*) AS n FROM corrections").fetchone()["n"]
    assert n_corrections == 1

    # Erreurs contractuelles : tag hors ALL_TAGS → 422, id inconnu → 404
    assert client.post(f"/api/deaths/{d1.id}/validate",
                       json={"tag": "Pas un tag"}).status_code == 422
    assert client.post("/api/deaths/999999/validate",
                       json={"tag": TAG_MISPLAY}).status_code == 404


# ---------------------------------------------------------------------------
# 4. Cohérence finale : tag_counts, kpi_summary, idempotence
# ---------------------------------------------------------------------------

def test_tag_counts_and_kpi_after_validation(env):
    """Validé prioritaire dans tag_counts ; KPI cohérents avec la partie."""
    counts = db.tag_counts(env.conn)
    expected = {tag: 1 for tag in DEMO_EXPECTED_TAGS.values() if tag}
    expected[TAG_MISPLAY] = 1                      # D6 validée manuellement
    assert counts == expected
    assert sum(counts.values()) == N_DEMO_DEATHS

    kpi = db.kpi_summary(env.conn)
    assert kpi["n_matches"] == 1
    assert kpi["winrate"] == pytest.approx(1.0)
    assert kpi["avg_deaths"] == pytest.approx(env.match.deaths)
    assert kpi["avg_cs_min"] == pytest.approx(env.match.cs_min)
    assert kpi["avg_kp"] == pytest.approx(env.match.kp)
    assert kpi["deaths_trend"] is None             # une seule partie


def test_reingest_is_idempotent_and_keeps_validation(env):
    """Re-traiter la même partie ne duplique rien et garde les validations."""
    match = pipeline.process_match(env.conn, env.settings, *env.dtos)
    assert match.match_id == DEMO_MATCH_ID
    assert len(db.list_matches(env.conn)) == 1
    deaths = db.list_deaths(env.conn, DEMO_MATCH_ID)
    assert len(deaths) == N_DEMO_DEATHS
    assert {d.death_index: _head_tag(d) for d in deaths} == DEMO_EXPECTED_TAGS
    assert deaths[5].tag_validated == TAG_MISPLAY  # préservée par index
    assert deaths[5].note == "teamfight perdu"
    assert deaths[0].tag_validated == TAG_DIVE
