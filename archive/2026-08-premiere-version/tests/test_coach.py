"""Tests du module coach (analyses + constats) sur le scénario de démo."""
from __future__ import annotations

from autopsie import coach, db, pipeline
from autopsie.config import Settings, Thresholds
from autopsie.models import Death
from tests.factories import demo_game


def _conn(tmp_path):
    settings = Settings(db_path=tmp_path / "t.sqlite3",
                        assets_dir=tmp_path / "assets", out_dir=tmp_path / "out")
    conn = db.connect(settings.db_path)
    pipeline.process_match(conn, settings, *demo_game())
    return conn


def test_phases_du_scenario_demo(tmp_path):
    conn = _conn(tmp_path)
    r = coach.build_report(conn)
    conn.close()
    # D1 6:00 / D5 14:30 / D2 15:00 / D3 21:00 → mid ; D4 25:00 / D6 28:00 → late
    assert r.deaths_by_phase == {"early": 1, "mid": 3, "late": 2}
    assert r.n_deaths == 6 and r.n_matches == 1


def test_analyses_agregees_demo(tmp_path):
    conn = _conn(tmp_path)
    r = coach.build_report(conn)
    conn.close()
    assert r.first_death_avg_min == 6.0            # première mort à 6:00
    # 4 morts sur 6 à plus de 2 500 u d'un allié (D2, D3, D4, D5)
    assert abs(r.isolated_share - 4 / 6) < 1e-9
    # équipe bleue à +75 or/min : devant de ≥ 500 or dès ~la minute 9 —
    # D1 (min 6, +275) est sous le seuil, les 5 autres morts sont "devant"
    assert abs(r.ahead_share - 5 / 6) < 1e-9 and r.behind_share == 0.0
    # le JOUEUR de la démo ne pose aucune ward (seuls pid 5 et 10 wardent) :
    # 0 ward/min et un trou de 30 min — le constat vision doit se déclencher
    assert r.wards_per_min == 0.0
    assert r.longest_ward_gap_min == 30.0
    assert any(i.category == "vision" for i in r.insights)
    assert r.top_killer is not None
    assert r.damage_physical_share is not None and r.damage_physical_share > 0.5
    assert r.cs_slices and all(v > 0 for _, v in r.cs_slices)
    # CS constant à 7/min dans la démo → toutes les tranches ≈ 7,0
    assert all(abs(v - 7.0) < 0.01 for _, v in r.cs_slices)


def test_constats_en_francais_et_priorises(tmp_path):
    conn = _conn(tmp_path)
    r = coach.build_report(conn)
    conn.close()
    assert r.insights, "le scénario démo doit déclencher des constats"
    prios = [i.priority for i in r.insights]
    assert prios == sorted(prios, reverse=True)
    for ins in r.insights:
        assert ins.title and ins.message and ins.evidence
        assert any(c.isdigit() for c in ins.evidence)   # preuve chiffrée
    # 100 % des morts "devant" → le constat anti-throw doit être présent
    assert any("avance" in i.title.lower() or "devant" in i.evidence.lower()
               for i in r.insights)


def test_fonctions_pures_cas_limites():
    assert coach.deaths_by_phase([]) == {"early": 0, "mid": 0, "late": 0}
    assert coach.cs_per_slice([]) == []
    assert coach.isolated_share([], Thresholds()) is None
    assert coach.gold_state_shares([]) == (None, None)
    assert coach.damage_profile([]) == (None, None)
    assert coach.top_killer([]) is None
    d = Death(match_id="M", death_index=1, game_ts_ms=100000, x=100, y=100,
              killer_champion=None)
    assert coach.top_killer([d]) is None               # exécution sans tueur
