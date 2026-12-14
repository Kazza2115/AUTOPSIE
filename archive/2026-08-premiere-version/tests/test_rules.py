"""Tests du moteur de règles M5 (spawns, R1-R5, tag_all_deaths).

Le module ``autopsie/ingest`` n'existant pas encore, les modèles sont
construits À LA MAIN, en miroir fidèle du scénario ``demo_game()`` documenté
dans ``tests/factories.py`` (mêmes timestamps, positions et événements).
"""
from __future__ import annotations

from dataclasses import replace


import tests.factories as F
from autopsie import db
from autopsie.config import Thresholds
from autopsie.models import (
    BuildingEvent,
    Death,
    KillEvent,
    MatchSummary,
    ObjectiveEvent,
    WardEvent,
)
from autopsie.rules import engine, geometry
from autopsie.rules.context import RuleContext, build_context
from autopsie.rules.spawns import derive_spawns, spawns_in_window

TH = Thresholds()
TEAM = 100          # équipe du joueur (pid 4, Vayne)
LAST_MINUTE = 30    # dernière frame du scénario demo


def _minute_of(ts_ms: int) -> int:
    """Frame la plus proche (convention ARCHITECTURE.md), bornée."""
    return min(LAST_MINUTE, (ts_ms + 30000) // 60000)


# --- Événements du scénario demo (mêmes valeurs que factories.demo_game) ----

# (ts_ms, killer_pid, victim_pid, x, y)
_DEMO_KILLS = [
    (360000, 9, 4, 10300, 1100),     # D1
    (540000, 4, 9, 10800, 1200),
    (720000, 3, 8, 7600, 7700),      # kill allié mid
    (870000, 6, 4, 2000, 12000),     # D5 (2e mort chronologique)
    (900000, 7, 4, 11100, 6900),     # D2
    (1260000, 7, 4, 7400, 7600),     # D3
    (1495000, 2, 7, 2000, 13000),    # kill allié 24:55 (bloque R1 sur D4)
    (1500000, 8, 4, 13500, 8600),    # D4
    (1620000, 4, 10, 7000, 7000),
    (1680000, 6, 4, 7000, 7800),     # D6
    (1682000, 1, 10, 7200, 7900),    # kill allié 28:02
]

# (ts_ms, monster_type, sub_type)
_DEMO_OBJECTIVES = [
    (570000, "RIFTHERALD", None),
    (600000, "DRAGON", "FIRE_DRAGON"),
    (930000, "DRAGON", "FIRE_DRAGON"),
    (1380000, "DRAGON", "FIRE_DRAGON"),
]

# WARD_PLACED : (ts_ms, creator_pid) — position approchée = poseur à la frame
_DEMO_WARDS_PLACED = [(150000, 5), (200000, 10), (420000, 5), (720000, 5), (860000, 5)]

# BUILDING_KILL : (ts_ms, owner_team, x, y)
_DEMO_BUILDINGS = [(960000, 100, 10504, 1029), (1020000, 200, 13866, 4505)]

# Calendrier attendu depuis les kills dragon 600000/930000/1380000 (30 min)
_EXPECTED_SPAWNS = [
    (300000, "DRAGON"),
    (480000, "RIFTHERALD"),
    (900000, "DRAGON"),
    (1200000, "BARON_NASHOR"),
    (1230000, "DRAGON"),
    (1680000, "DRAGON"),
]


def _demo_match() -> MatchSummary:
    return MatchSummary(
        match_id=F.DEMO_MATCH_ID, game_creation_ms=1755600000000, patch="16.16",
        champion="Vayne", win=True, duration_s=1800, kills=7, deaths=6,
        assists=8, cs=210, cs_min=7.0, kp=0.6, dmg_share=0.3, vision_score=32,
        gold=13500, role="BOTTOM", team_id=TEAM, participant_id=F.PLAYER_PID,
    )


def _demo_kill_events() -> list[KillEvent]:
    return [KillEvent(match_id=F.DEMO_MATCH_ID, ts_ms=ts,
                      killer_participant_id=killer, victim_participant_id=victim,
                      killer_team=F.team_of(killer), x=x, y=y)
            for ts, killer, victim, x, y in _DEMO_KILLS]


def _demo_objective_events() -> list[ObjectiveEvent]:
    return [ObjectiveEvent(match_id=F.DEMO_MATCH_ID, ts_ms=ts, monster_type=mt,
                           monster_sub_type=st, killer_team=200, x=9866, y=4414)
            for ts, mt, st in _DEMO_OBJECTIVES]


def _demo_ward_events() -> list[WardEvent]:
    events = []
    for ts, pid in _DEMO_WARDS_PLACED:
        x, y = F._pos(_minute_of(ts), pid)   # position approchée du poseur
        events.append(WardEvent(match_id=F.DEMO_MATCH_ID, ts_ms=ts,
                                event_type="PLACED", ward_type="YELLOW_TRINKET",
                                creator_participant_id=pid,
                                team_id=F.team_of(pid), x=x, y=y))
    # WARD_KILL sans position : doit être ignoré par R2
    events.append(WardEvent(match_id=F.DEMO_MATCH_ID, ts_ms=700000,
                            event_type="KILLED", ward_type="YELLOW_TRINKET",
                            creator_participant_id=7, team_id=200))
    return sorted(events, key=lambda e: e.ts_ms)


def _demo_building_events() -> list[BuildingEvent]:
    return [BuildingEvent(match_id=F.DEMO_MATCH_ID, ts_ms=ts, team_id=team,
                          lane="BOT_LANE", building_type="TOWER_BUILDING",
                          tower_type="OUTER_TURRET", x=x, y=y)
            for ts, team, x, y in _DEMO_BUILDINGS]


def _demo_deaths() -> list[Death]:
    """Les 6 morts du joueur, DÉJÀ enrichies (comme le ferait l'ingestion)."""
    deaths = []
    for i, (ts, killer, assists, x, y, _dmg) in enumerate(F.DEMO_DEATHS, start=1):
        minute = _minute_of(ts)
        allies = [p for p in range(1, 6) if p != F.PLAYER_PID]
        d_min, closest = min(
            (geometry.dist((x, y), F._pos(minute, p)), p) for p in allies)
        deaths.append(Death(
            match_id=F.DEMO_MATCH_ID, death_index=i, game_ts_ms=ts, x=x, y=y,
            killer_champion=F._CHAMPS[killer],
            assist_champions=[F._CHAMPS[a] for a in assists],
            n_killers=1 + len(assists),
            dist_closest_ally=d_min,
            closest_ally_champion=F._CHAMPS[closest],
        ))
    return deaths


def _demo_context() -> RuleContext:
    return RuleContext(
        match=_demo_match(),
        spawns=derive_spawns(_demo_objective_events(), 1800),
        kill_events=_demo_kill_events(),
        ward_events=_demo_ward_events(),
        building_events=_demo_building_events(),
    )


# ---------------------------------------------------------------------------
# spawns.py — testé isolément
# ---------------------------------------------------------------------------

def _dragon_kill(ts_ms: int) -> ObjectiveEvent:
    return ObjectiveEvent(match_id="M", ts_ms=ts_ms, monster_type="DRAGON",
                          monster_sub_type="FIRE_DRAGON", killer_team=200)


def test_derive_spawns_calendrier_demo():
    evs = [_dragon_kill(t) for t in (600000, 930000, 1380000)]
    assert derive_spawns(evs, 1800) == _EXPECTED_SPAWNS


def test_derive_spawns_borne_par_la_duree():
    evs = [_dragon_kill(t) for t in (600000, 930000, 1380000)]
    spawns = derive_spawns(evs, 1500)   # partie de 25 min
    assert (1680000, "DRAGON") not in spawns          # re-spawn après la fin
    assert (1230000, "DRAGON") in spawns
    assert derive_spawns([], 240) == []               # partie de 4 min : rien


def test_derive_spawns_baron_et_heraut():
    baron = ObjectiveEvent(match_id="M", ts_ms=1400000, monster_type="BARON_NASHOR",
                           monster_sub_type=None, killer_team=100)
    herald = ObjectiveEvent(match_id="M", ts_ms=570000, monster_type="RIFTHERALD",
                            monster_sub_type=None, killer_team=200)
    spawns = derive_spawns([baron, herald], 1800)
    assert (1760000, "BARON_NASHOR") in spawns        # kill + 360 s
    # Le héraut n'a pas de re-spawn dérivé : un seul spawn fixe à 8:00
    assert [s for s in spawns if s[1] == "RIFTHERALD"] == [(480000, "RIFTHERALD")]


def test_spawns_in_window_bornes_incluses():
    evs = [_dragon_kill(t) for t in (600000, 930000, 1380000)]
    spawns = derive_spawns(evs, 1800)
    assert spawns_in_window(spawns, 900000, 1230000) == [
        (900000, "DRAGON"), (1200000, "BARON_NASHOR"), (1230000, "DRAGON")]
    assert spawns_in_window(spawns, 1260000, 1320000) == []


# ---------------------------------------------------------------------------
# engine.py — vérité terrain du scénario demo (test obligatoire)
# ---------------------------------------------------------------------------

def test_demo_tags_de_tete():
    ctx = _demo_context()
    for death in _demo_deaths():
        tags = engine.tag_death(death, ctx, TH)
        head = tags[0].tag if tags else None
        assert head == F.DEMO_EXPECTED_TAGS[death.death_index], (
            f"mort {death.death_index} : {head!r} != "
            f"{F.DEMO_EXPECTED_TAGS[death.death_index]!r} ({tags})")


def test_demo_mort_6_aucun_tag():
    ctx = _demo_context()
    d6 = _demo_deaths()[5]
    assert engine.tag_death(d6, ctx, TH) == []


def test_tags_tries_par_confiance_decroissante():
    ctx = _demo_context()
    for death in _demo_deaths():
        tags = engine.tag_death(death, ctx, TH)
        confs = [t.confidence for t in tags]
        assert confs == sorted(confs, reverse=True)
        for t in tags:                       # détail chiffré présent
            assert t.details and any(c.isdigit() for c in t.details)


# ---------------------------------------------------------------------------
# Contre-cas unitaires, règle par règle
# ---------------------------------------------------------------------------

def test_r1_bloquee_par_kill_allie_a_10s():
    ctx = _demo_context()
    d3 = _demo_deaths()[3]                   # mort 4 (21:00) → R1 dans la démo
    assert engine.tag_death(d3, ctx, TH)[0].rule == "R1"
    ally_kill = KillEvent(match_id=F.DEMO_MATCH_ID, ts_ms=d3.game_ts_ms + 5000,
                          killer_participant_id=2, victim_participant_id=7,
                          killer_team=TEAM, x=7000, y=7000)
    blocked = replace(ctx, kill_events=ctx.kill_events + [ally_kill])
    assert all(t.rule != "R1" for t in engine.tag_death(d3, blocked, TH))


def test_r2_bloquee_par_ward_alliee_proche_recente():
    ctx = _demo_context()
    d2 = _demo_deaths()[2]                   # mort 3 (15:00) → R2 dans la démo
    assert engine.tag_death(d2, ctx, TH)[0].rule == "R2"
    near_ward = WardEvent(match_id=F.DEMO_MATCH_ID, ts_ms=d2.game_ts_ms - 30000,
                          event_type="PLACED", ward_type="CONTROL_WARD",
                          creator_participant_id=5, team_id=TEAM, x=11000, y=6800)
    blocked = replace(ctx, ward_events=ctx.ward_events + [near_ward])
    assert all(t.rule != "R2" for t in engine.tag_death(d2, blocked, TH))


def test_r2_ignore_ward_sans_position_et_ward_ennemie():
    ctx = _demo_context()
    d2 = _demo_deaths()[2]
    no_pos = WardEvent(match_id=F.DEMO_MATCH_ID, ts_ms=d2.game_ts_ms - 30000,
                       event_type="PLACED", ward_type="YELLOW_TRINKET",
                       creator_participant_id=5, team_id=TEAM)   # x/y absents
    enemy = WardEvent(match_id=F.DEMO_MATCH_ID, ts_ms=d2.game_ts_ms - 20000,
                      event_type="PLACED", ward_type="YELLOW_TRINKET",
                      creator_participant_id=7, team_id=200, x=11000, y=6800)
    ctx2 = replace(ctx, ward_events=ctx.ward_events + [no_pos, enemy])
    assert engine.tag_death(d2, ctx2, TH)[0].rule == "R2"        # toujours taggée


def test_r3_bloquee_si_distance_sous_le_seuil():
    ctx = _demo_context()
    d5 = _demo_deaths()[1]                   # mort 2 (14:30) → R3 dans la démo
    assert engine.tag_death(d5, ctx, TH)[0].rule == "R3"
    # Même mort, mais dans la fosse du drake (~20 u < 7500) → R3 muette
    near_pit = replace(d5, x=9800, y=4400)
    assert all(t.rule != "R3" for t in engine.tag_death(near_pit, ctx, TH))


def test_r4_bloquee_si_tour_detruite_avant_la_mort():
    ctx = _demo_context()
    d1 = _demo_deaths()[0]                   # mort 1 (6:00) → R4 dans la démo
    assert engine.tag_death(d1, ctx, TH)[0].rule == "R4"
    t1_down = BuildingEvent(match_id=F.DEMO_MATCH_ID, ts_ms=300000, team_id=TEAM,
                            lane="BOT_LANE", building_type="TOWER_BUILDING",
                            tower_type="OUTER_TURRET", x=10504, y=1029)
    blocked = replace(ctx, building_events=ctx.building_events + [t1_down])
    assert all(t.rule != "R4" for t in engine.tag_death(d1, blocked, TH))
    # Tour détruite APRÈS la mort → toujours debout à t → R4 tient
    later = replace(t1_down, ts_ms=400000)
    still = replace(ctx, building_events=ctx.building_events + [later])
    assert engine.tag_death(d1, still, TH)[0].rule == "R4"


def test_r4_bloquee_sous_le_min_killers():
    ctx = _demo_context()
    d1 = replace(_demo_deaths()[0], n_killers=1, assist_champions=[])
    assert all(t.rule != "R4" for t in engine.tag_death(d1, ctx, TH))


def test_r5_confiance_plafonnee_a_0_5():
    ctx = _demo_context()
    d4 = _demo_deaths()[4]                   # mort 5 (25:00) → R5 dans la démo
    tags = engine.tag_death(d4, ctx, TH)
    r5 = [t for t in tags if t.rule == "R5"]
    assert len(r5) == 1
    assert r5[0].confidence == 0.5
    assert r5[0].tag == "Une vague de trop"


# ---------------------------------------------------------------------------
# context.build_context + tag_all_deaths (aller-retour base)
# ---------------------------------------------------------------------------

def _populated_db():
    conn = db.connect(":memory:")
    match = _demo_match()
    db.upsert_match(conn, match)
    db.replace_deaths(conn, match.match_id, _demo_deaths())
    db.replace_kill_events(conn, match.match_id, _demo_kill_events())
    db.replace_objective_events(conn, match.match_id, _demo_objective_events())
    db.replace_ward_events(conn, match.match_id, _demo_ward_events())
    db.replace_building_events(conn, match.match_id, _demo_building_events())
    return conn, match


def test_build_context_lit_la_base():
    conn, match = _populated_db()
    ctx = build_context(conn, match)
    assert ctx.match is match
    assert ctx.spawns == _EXPECTED_SPAWNS
    assert len(ctx.kill_events) == len(_DEMO_KILLS)
    assert len(ctx.ward_events) == len(_DEMO_WARDS_PLACED) + 1
    assert len(ctx.building_events) == len(_DEMO_BUILDINGS)
    conn.close()


def test_tag_all_deaths_ecrit_en_base():
    conn, match = _populated_db()
    n = engine.tag_all_deaths(conn, match, TH)
    assert n == 6
    for death in db.list_deaths(conn, match.match_id):
        head = death.tags_proposed[0].tag if death.tags_proposed else None
        assert head == F.DEMO_EXPECTED_TAGS[death.death_index]
    conn.close()


def test_double_tag_r1_r5_trie_par_confiance_decroissante():
    """Cas discriminant pour le TRI : une mort en lane profonde ennemie,
    isolée et sans enjeu déclenche R1 (0.7) ET R5 (0.5) — l'ordre compte."""
    ctx = RuleContext(match=_demo_match(), spawns=derive_spawns([], 1800),
                      kill_events=[], ward_events=[], building_events=[])
    death = Death(
        match_id=F.DEMO_MATCH_ID, death_index=1, game_ts_ms=1500000,
        x=13500, y=8600, killer_champion="Syndra",
        n_killers=1, dist_closest_ally=6000.0,
    )
    tags = engine.tag_death(death, ctx, TH)
    assert [t.rule for t in tags] == ["R1", "R5"]
    assert [t.confidence for t in tags] == [0.7, 0.5]
