"""Fabriques de DTO Riot synthétiques pour les tests (aucun réseau requis).

Les formes JSON reproduisent fidèlement match-v5 : ``metadata``/``info``,
``participantFrames`` indexées par des CLÉS CHAÎNES, événements typés, etc.

``demo_game()`` construit une partie de 30 min avec 6 morts du joueur,
chacune conçue pour déclencher une règle précise du GDD §6 :

    D1  6:00  (10300, 1100)  → R4 Dive subi (2 tueurs, < 900 de sa tour bot)
    D2 15:00  (11100, 6900)  → R2 Facecheck (jungle ennemie, pas de ward < 90 s)
    D3 21:00  (7400, 7600)   → R1 Mort isolée sans enjeu
    D4 25:00  (13500, 8600)  → R5 Overstay (lane bot profonde, au-delà T2)
    D5 14:30  (2000, 12000)  → R3 Pré-objectif (drake spawn 15:00, à ~10900 unités)
    D6 28:00  (7000, 7800)   → aucun tag (teamfight, alliés proches → manuel/M7)

Le joueur est pid 4 (Vayne, équipe bleue 100), PUUID "PUUID-4".
"""
from __future__ import annotations

PLAYER_PID = 4
PLAYER_PUUID = "PUUID-4"
DEMO_MATCH_ID = "EUW1_4242"

_CHAMPS = {1: "Ornn", 2: "Vi", 3: "Ahri", 4: "Vayne", 5: "Thresh",
           6: "Darius", 7: "LeeSin", 8: "Syndra", 9: "Jinx", 10: "Leona"}
_ROLES = {1: "TOP", 2: "JUNGLE", 3: "MIDDLE", 4: "BOTTOM", 5: "UTILITY",
          6: "TOP", 7: "JUNGLE", 8: "MIDDLE", 9: "BOTTOM", 10: "UTILITY"}


def team_of(pid: int) -> int:
    return 100 if pid <= 5 else 200


# ---------------------------------------------------------------------------
# Match DTO
# ---------------------------------------------------------------------------

def make_participant(pid: int, **over) -> dict:
    base = {
        "participantId": pid,
        "puuid": f"PUUID-{pid}",
        "championName": _CHAMPS[pid],
        "teamId": team_of(pid),
        "teamPosition": _ROLES[pid],
        "riotIdGameName": "Somalien Affamé" if pid == PLAYER_PID else f"Joueur{pid}",
        "riotIdTagline": "STP" if pid == PLAYER_PID else "EUW",
        "kills": 4, "deaths": 4, "assists": 6,
        "totalMinionsKilled": 160, "neutralMinionsKilled": 10,
        "goldEarned": 11000, "totalDamageDealtToChampions": 14000,
        "visionScore": 25, "win": team_of(pid) == 100,
    }
    base.update(over)
    return base


def make_match_dto(participants: list[dict] | None = None, *,
                   match_id: str = DEMO_MATCH_ID,
                   duration_s: int = 1800,
                   game_version: str = "16.16.700.1234",
                   queue_id: int = 420,
                   game_creation_ms: int = 1755600000000) -> dict:
    if participants is None:
        participants = [make_participant(pid) for pid in range(1, 11)]
    return {
        "metadata": {
            "matchId": match_id,
            "participants": [p["puuid"] for p in participants],
        },
        "info": {
            "gameCreation": game_creation_ms,
            "gameDuration": duration_s,       # secondes (post-11.20)
            "gameVersion": game_version,
            "queueId": queue_id,
            "participants": participants,
            "teams": [{"teamId": 100}, {"teamId": 200}],
        },
    }


# ---------------------------------------------------------------------------
# Timeline DTO
# ---------------------------------------------------------------------------

def make_participant_frame(pid: int, x: int, y: int, *, total_gold: int = 5000,
                           current_gold: int = 500, cs: int = 100,
                           jungle_cs: int = 0, xp: int = 8000) -> dict:
    return {
        "participantId": pid,
        "position": {"x": x, "y": y},
        "totalGold": total_gold, "currentGold": current_gold,
        "minionsKilled": cs, "jungleMinionsKilled": jungle_cs,
        "xp": xp, "level": max(1, min(18, xp // 800 + 1)),
    }


def make_frame(ts_ms: int, pframes: dict[int, dict], events: list[dict] | None = None) -> dict:
    return {
        "timestamp": ts_ms,
        "participantFrames": {str(pid): pf for pid, pf in pframes.items()},
        "events": events or [],
    }


def make_timeline_dto(frames: list[dict], *, match_id: str = DEMO_MATCH_ID,
                      puuids: dict[int, str] | None = None) -> dict:
    if puuids is None:
        puuids = {pid: f"PUUID-{pid}" for pid in range(1, 11)}
    return {
        "metadata": {"matchId": match_id, "participants": list(puuids.values())},
        "info": {
            "frameInterval": 60000,
            "frames": frames,
            "participants": [
                {"participantId": pid, "puuid": pu} for pid, pu in puuids.items()
            ],
        },
    }


def make_champion_kill(ts_ms: int, victim_id: int, killer_id: int, *,
                       assists: list[int] | None = None, x: int = 7500,
                       y: int = 7500,
                       victim_damage_received: list[dict] | None = None) -> dict:
    ev = {
        "type": "CHAMPION_KILL", "timestamp": ts_ms,
        "killerId": killer_id, "victimId": victim_id,
        "assistingParticipantIds": assists or [],
        "position": {"x": x, "y": y},
    }
    if victim_damage_received is not None:
        ev["victimDamageReceived"] = victim_damage_received
    return ev


def make_damage(pid: int, *, physical: int = 0, magic: int = 0, true: int = 0,
                name: str | None = None, spell: str = "Attack") -> dict:
    return {
        "participantId": pid, "name": name or _CHAMPS.get(pid, "Minion"),
        "spellName": spell, "spellSlot": 0, "basic": spell == "Attack",
        "type": "OTHER", "physicalDamage": physical, "magicDamage": magic,
        "trueDamage": true,
    }


def make_ward_placed(ts_ms: int, creator_id: int, ward_type: str = "YELLOW_TRINKET") -> dict:
    # NB : pas de position dans le vrai DTO — c'est toute la subtilité de R2.
    return {"type": "WARD_PLACED", "timestamp": ts_ms,
            "creatorId": creator_id, "wardType": ward_type}


def make_ward_kill(ts_ms: int, killer_id: int, ward_type: str = "YELLOW_TRINKET") -> dict:
    return {"type": "WARD_KILL", "timestamp": ts_ms,
            "killerId": killer_id, "wardType": ward_type}


def make_elite_kill(ts_ms: int, killer_id: int, *, monster_type: str = "DRAGON",
                    sub_type: str | None = "FIRE_DRAGON",
                    x: int = 9866, y: int = 4414) -> dict:
    ev = {"type": "ELITE_MONSTER_KILL", "timestamp": ts_ms,
          "killerId": killer_id, "killerTeamId": team_of(killer_id),
          "monsterType": monster_type, "position": {"x": x, "y": y},
          "assistingParticipantIds": []}
    if sub_type:
        ev["monsterSubType"] = sub_type
    return ev


def make_building_kill(ts_ms: int, killer_id: int, owner_team: int, *,
                       lane: str = "BOT_LANE", tower: str = "OUTER_TURRET",
                       x: int = 10504, y: int = 1029) -> dict:
    return {"type": "BUILDING_KILL", "timestamp": ts_ms, "killerId": killer_id,
            "teamId": owner_team, "buildingType": "TOWER_BUILDING",
            "towerType": tower, "laneType": lane, "position": {"x": x, "y": y},
            "assistingParticipantIds": []}


# ---------------------------------------------------------------------------
# Partie de démonstration complète
# ---------------------------------------------------------------------------

# Positions de laning par défaut (minutes 1-14)
_LANING = {1: (1700, 11500), 2: (4600, 7800), 3: (6200, 6200),
           4: (11000, 1500), 5: (10600, 1300),
           6: (3500, 13500), 7: (10400, 8000), 8: (8500, 8500),
           9: (13400, 3400), 10: (13500, 3000)}
# Positions groupées mid/late (minutes 15+)
_GROUPED = {1: (6500, 6800), 2: (6300, 7000), 3: (6700, 6600),
            4: (6800, 7100), 5: (6600, 7000),
            6: (8600, 8700), 7: (8400, 8900), 8: (8800, 8500),
            9: (8500, 8300), 10: (8700, 9000)}
_BASE = {pid: ((500 + pid * 30, 500 + pid * 20) if pid <= 5
               else (14500 - pid * 30, 14500 - pid * 20)) for pid in range(1, 11)}

# Surcharges (minute, pid) → (x, y) pour sculpter les scénarios de règles
_OVERRIDES = {
    (6, 4): (10300, 1100), (6, 5): (10600, 900),          # D1 dive bot
    (14, 4): (2000, 12000), (14, 5): (600, 600),          # D5 top / supp en base
    (15, 4): (11100, 6900),                               # D2 jungle ennemie
    (21, 4): (7400, 7600),                                # D3 isolé rivière mid
    (21, 1): (11000, 2200), (21, 2): (9500, 2500),        # alliés botside → > 2500
    (21, 3): (10200, 1500), (21, 5): (11500, 1800),
    (25, 4): (13500, 8600),                               # D4 lane bot profonde
    (28, 4): (7000, 7800),                                # D6 teamfight mid
    (28, 1): (7600, 8300), (28, 2): (6300, 7200),         # alliés proches → < 2500
    (28, 3): (6800, 8500), (28, 5): (7300, 7100),
}

# Morts du joueur : (ts_ms, killer, assists, x, y, dégâts reçus)
DEMO_DEATHS = [
    (360000, 9, [10], 10300, 1100,
     [dict(pid=9, physical=820), dict(pid=10, magic=450)]),          # D1 → R4
    (870000, 6, [], 2000, 12000, [dict(pid=6, physical=1350)]),      # D5 → R3
    (900000, 7, [], 11100, 6900, [dict(pid=7, physical=1100)]),      # D2 → R2
    (1260000, 7, [], 7400, 7600, [dict(pid=7, physical=1500)]),      # D3 → R1
    (1500000, 8, [9], 13500, 8600,
     [dict(pid=8, magic=1400), dict(pid=9, physical=600)]),          # D4 → R5
    (1680000, 6, [7, 8, 9], 7000, 7800,
     [dict(pid=6, physical=700), dict(pid=8, magic=900)]),           # D6 → aucun
]

# Tag attendu par index de mort (1-based, ordre chronologique) — vérité terrain
DEMO_EXPECTED_TAGS = {1: "Dive / gank subi", 2: "Position pré-objectif",
                      3: "Facecheck / vision", 4: "Fight sans enjeu",
                      5: "Une vague de trop", 6: None}


def _pos(minute: int, pid: int) -> tuple[int, int]:
    if (minute, pid) in _OVERRIDES:
        return _OVERRIDES[(minute, pid)]
    if minute == 0:
        return _BASE[pid]
    if minute <= 14:
        return _LANING[pid]
    return _GROUPED[pid]


def _gold(minute: int, pid: int) -> int:
    g = 500 + minute * 380 + pid * 7
    if pid <= 5:
        g += minute * 15   # équipe bleue légèrement devant
    return g


def _demo_kill(death: tuple) -> dict:
    """(ts, killer, assists, x, y, dmg) → événement CHAMPION_KILL du joueur."""
    ts, killer, assists, x, y, dmg = death
    return make_champion_kill(
        ts, PLAYER_PID, killer, assists=assists, x=x, y=y,
        victim_damage_received=[
            make_damage(d["pid"], physical=d.get("physical", 0),
                        magic=d.get("magic", 0), true=d.get("true", 0))
            for d in dmg
        ],
    )


def demo_game() -> tuple[dict, dict]:
    """Partie synthétique complète : (match_dto, timeline_dto)."""
    participants = [make_participant(pid) for pid in range(1, 11)]
    # Scoreboard du joueur : 7/6/8, 210 CS en 30 min, KP 60 %
    participants[PLAYER_PID - 1].update({
        "kills": 7, "deaths": 6, "assists": 8,
        "totalMinionsKilled": 190, "neutralMinionsKilled": 20,
        "goldEarned": 13500, "totalDamageDealtToChampions": 22000,
        "visionScore": 32,
    })
    # Équipe bleue : 25 kills au total (7+8 → KP = 0,60)
    for pid, k in ((1, 4), (2, 6), (3, 6), (5, 2)):
        participants[pid - 1]["kills"] = k
    match_dto = make_match_dto(participants)

    events: list[dict] = [
        make_ward_placed(150000, 5), make_ward_placed(200000, 10),
        make_ward_placed(420000, 5),
        _demo_kill(DEMO_DEATHS[0]),               # D1 6:00
        make_champion_kill(540000, 9, 4, assists=[5], x=10800, y=1200),
        make_elite_kill(570000, 7, monster_type="RIFTHERALD",
                        sub_type=None, x=4952, y=10387),               # héraut 9:30
        make_elite_kill(600000, 7),                                    # drake 10:00
        make_ward_placed(720000, 5), make_ward_kill(700000, 7),
        make_champion_kill(720000, 8, 3, x=7600, y=7700),              # kill allié mid
        make_ward_placed(860000, 5),                                   # ward 14:20 (loin)
        _demo_kill(DEMO_DEATHS[1]),               # D5 14:30
        _demo_kill(DEMO_DEATHS[2]),               # D2 15:00
        make_elite_kill(930000, 7),                                    # drake 15:30
        make_building_kill(960000, 9, 100),                            # tour bot bleue 16:00
        make_building_kill(1020000, 4, 200, x=13866, y=4505),          # tour bot rouge 17:00
        _demo_kill(DEMO_DEATHS[3]),               # D3 21:00
        make_elite_kill(1380000, 7),                                   # drake 23:00 → respawn 28:00
        make_champion_kill(1495000, 7, 2, x=2000, y=13000),            # kill allié 24:55
        _demo_kill(DEMO_DEATHS[4]),               # D4 25:00
        make_champion_kill(1620000, 10, 4, x=7000, y=7000),
        _demo_kill(DEMO_DEATHS[5]),               # D6 28:00
        make_champion_kill(1682000, 10, 1, x=7200, y=7900),            # kill allié 28:02
    ]

    n_minutes = 30
    frames = []
    for m in range(n_minutes + 1):
        lo, hi = m * 60000 - 60000, m * 60000
        frame_events = sorted(
            (e for e in events if lo < e["timestamp"] <= hi),
            key=lambda e: e["timestamp"],
        )
        pframes = {
            pid: make_participant_frame(
                pid, *_pos(m, pid),
                total_gold=_gold(m, pid), current_gold=200 + (m * 37) % 1200,
                cs=(m * 7 if _ROLES[pid] in ("BOTTOM", "MIDDLE") else m * 5),
                jungle_cs=(m * 4 if _ROLES[pid] == "JUNGLE" else 0),
                xp=m * 550)
            for pid in range(1, 11)
        }
        frames.append(make_frame(m * 60000, pframes, frame_events))

    return match_dto, make_timeline_dto(frames)
