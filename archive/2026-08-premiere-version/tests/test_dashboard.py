"""Tests du tableau de bord HTML et du filtre de début de suivi."""
from __future__ import annotations

from autopsie import db, pipeline
from autopsie.config import Settings
from autopsie.dashboard import build_dashboard
from tests.factories import DEMO_MATCH_ID, demo_game


def _settings(tmp_path) -> Settings:
    return Settings(db_path=tmp_path / "t.sqlite3",
                    assets_dir=tmp_path / "assets", out_dir=tmp_path / "out")


def test_dashboard_complet_sur_la_demo(tmp_path):
    settings = _settings(tmp_path)
    conn = db.connect(settings.db_path)
    pipeline.process_match(conn, settings, *demo_game())
    path = build_dashboard(conn, settings)
    conn.close()

    html = path.read_text(encoding="utf-8")
    assert path.name == "dashboard.html"
    assert "Vayne" in html and DEMO_MATCH_ID in html
    assert html.count("data:image/png;base64,") >= 2   # heatmap + carte
    assert "<svg" in html and "cible ≤ 5" in html
    assert "Dive / gank subi" in html                  # tags présents
    assert "prefers-color-scheme" in html              # thème sombre défini
    assert "{" not in html.split("<style>")[0]         # pas de format oublié


def test_dashboard_base_vide(tmp_path):
    settings = _settings(tmp_path)
    conn = db.connect(settings.db_path)
    path = build_dashboard(conn, settings)
    conn.close()
    assert "Aucune partie en base" in path.read_text(encoding="utf-8")


def test_since_epoch_formats():
    s1 = Settings(since="2026-08-19")
    s2 = Settings(since="19.08.2026")
    s3 = Settings(since="19/08/2026")
    assert s1.since_epoch_s == s2.since_epoch_s == s3.since_epoch_s
    assert s1.since_epoch_s is not None
    assert Settings().since_epoch_s is None


def test_since_illisible_leve_une_erreur():
    import pytest
    with pytest.raises(ValueError):
        _ = Settings(since="hier").since_epoch_s
