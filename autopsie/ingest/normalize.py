"""Normalisation des DTO Riot match-v5 → modèles internes (M1).

Fonctions PURES : dicts (match / timeline) en entrée, dataclasses de
``models.py`` en sortie. Aucune IO, aucun réseau — testable hors-ligne.

Conventions imposées (ARCHITECTURE.md) :
- frame la plus proche d'un instant t (ms) : ``minute = (t + 30000) // 60000``,
  bornée à la dernière frame ; minute d'une frame = ``round(ts / 60000)``
  (les frames réelles ont un léger jitter) ;
- ``gameDuration`` : secondes si < 100000, sinon millisecondes (vieux matchs) ;
- position des wards : la timeline ne la fournit PAS → approchée par la
  position du POSEUR à la frame la plus proche du WARD_PLACED (GDD §6 R2).
"""
from __future__ import annotations

import math

from ..models import (
    BuildingEvent,
    Death,
    KillEvent,
    MatchSummary,
    ObjectiveEvent,
    PlayerFrame,
    WardEvent,
)

# Au-delà de ce seuil, gameDuration est en millisecondes (parties < 11.20).
_MS_DURATION_THRESHOLD = 100_000


# ---------------------------------------------------------------------------
# Aides internes (pures)
# ---------------------------------------------------------------------------

def _participants(match_dto: dict) -> list[dict]:
    return match_dto["info"]["participants"]


def _find_participant(match_dto: dict, puuid: str) -> dict:
    """Participant du joueur via ``info.participants[].puuid``."""
    for p in _participants(match_dto):
        if p.get("puuid") == puuid:
            return p
    raise ValueError(f"puuid introuvable dans le match : {puuid}")


def _champion_by_pid(match_dto: dict) -> dict[int, str]:
    return {p["participantId"]: p["championName"] for p in _participants(match_dto)}


def _team_by_pid(match_dto: dict) -> dict[int, int]:
    return {p["participantId"]: p["teamId"] for p in _participants(match_dto)}


def _duration_s(match_dto: dict) -> int:
    raw = match_dto["info"]["gameDuration"]
    return int(raw // 1000) if raw >= _MS_DURATION_THRESHOLD else int(raw)


def _frames(timeline_dto: dict) -> list[dict]:
    return timeline_dto["info"]["frames"]


def _frame_minute(frame: dict) -> int:
    return round(frame["timestamp"] / 60000)


def _closest_frame(frames: list[dict], ts_ms: int) -> dict | None:
    """Frame la plus proche de t : minute cible (t+30000)//60000, bornée."""
    if not frames:
        return None
    target = (ts_ms + 30000) // 60000
    return min(frames, key=lambda f: abs(_frame_minute(f) - target))


def _frame_positions(frame: dict) -> dict[int, tuple[int, int]]:
    """pid → (x, y) d'une frame (clés de participantFrames = chaînes)."""
    out: dict[int, tuple[int, int]] = {}
    for key, pf in frame.get("participantFrames", {}).items():
        pos = pf.get("position") or {}
        if "x" in pos and "y" in pos:
            out[int(key)] = (int(pos["x"]), int(pos["y"]))
    return out


def _team_gold_diff(frame: dict, team_by_pid: dict[int, int], team_id: int) -> int:
    """Σ totalGold équipe − Σ totalGold adverse, sur une frame."""
    ours = theirs = 0
    for key, pf in frame.get("participantFrames", {}).items():
        gold = int(pf.get("totalGold", 0))
        if team_by_pid.get(int(key)) == team_id:
            ours += gold
        else:
            theirs += gold
    return ours - theirs


def _iter_events(timeline_dto: dict, *types: str) -> list[dict]:
    """Événements des types demandés, toutes frames, triés par timestamp."""
    events = [
        ev
        for frame in _frames(timeline_dto)
        for ev in frame.get("events", [])
        if ev.get("type") in types
    ]
    events.sort(key=lambda ev: ev["timestamp"])
    return events


def _match_id(match_dto: dict) -> str:
    return match_dto["metadata"]["matchId"]


def _damage_summary(received: list[dict]) -> dict:
    """Agrège ``victimDamageReceived`` : totaux par type + par source (desc)."""
    physical = magic = true = 0
    per_source: dict[str, int] = {}
    for hit in received:
        p = int(hit.get("physicalDamage", 0))
        m = int(hit.get("magicDamage", 0))
        t = int(hit.get("trueDamage", 0))
        physical += p
        magic += m
        true += t
        name = hit.get("name") or "?"
        per_source[name] = per_source.get(name, 0) + p + m + t
    sources = [
        {"name": name, "total": total}
        for name, total in sorted(per_source.items(), key=lambda kv: (-kv[1], kv[0]))
    ]
    return {
        "total": physical + magic + true,
        "physical": physical,
        "magic": magic,
        "true": true,
        "par_source": sources,
    }


# ---------------------------------------------------------------------------
# API publique (contrat ARCHITECTURE.md §M1)
# ---------------------------------------------------------------------------

def normalize_match(match_dto: dict, puuid: str) -> MatchSummary:
    """Scoreboard du joueur (ligne ``matches``) depuis le DTO match-v5."""
    info = match_dto["info"]
    p = _find_participant(match_dto, puuid)
    duration_s = _duration_s(match_dto)

    cs = int(p.get("totalMinionsKilled", 0)) + int(p.get("neutralMinionsKilled", 0))
    cs_min = cs / (duration_s / 60) if duration_s else 0.0

    teammates = [q for q in _participants(match_dto) if q["teamId"] == p["teamId"]]
    team_kills = sum(int(q.get("kills", 0)) for q in teammates)
    kp = (int(p.get("kills", 0)) + int(p.get("assists", 0))) / max(1, team_kills)

    team_dmg = sum(int(q.get("totalDamageDealtToChampions", 0)) for q in teammates)
    dmg_share = int(p.get("totalDamageDealtToChampions", 0)) / max(1, team_dmg)

    # Patch : deux premiers segments de gameVersion (ex. "16.16.700.1234" → "16.16")
    patch = ".".join(str(info.get("gameVersion", "")).split(".")[:2])

    return MatchSummary(
        match_id=_match_id(match_dto),
        game_creation_ms=int(info.get("gameCreation", 0)),
        patch=patch,
        champion=p.get("championName", ""),
        win=bool(p.get("win", False)),
        duration_s=duration_s,
        kills=int(p.get("kills", 0)),
        deaths=int(p.get("deaths", 0)),
        assists=int(p.get("assists", 0)),
        cs=cs,
        cs_min=cs_min,
        kp=kp,
        dmg_share=dmg_share,
        vision_score=int(p.get("visionScore", 0)),
        gold=int(p.get("goldEarned", 0)),
        role=p.get("teamPosition") or p.get("individualPosition") or "",
        team_id=int(p["teamId"]),
        participant_id=int(p["participantId"]),
    )


def extract_player_frames(timeline_dto: dict, match_dto: dict, puuid: str) -> list[PlayerFrame]:
    """Frames minute du joueur (table ``frames_perso``), avec team_gold_diff."""
    player = _find_participant(match_dto, puuid)
    pid, team = int(player["participantId"]), int(player["teamId"])
    team_by_pid = _team_by_pid(match_dto)
    mid = _match_id(match_dto)

    # La timeline réelle se termine par une frame PARTIELLE hors grille 60 s :
    # si la partie finit < 30 s après la dernière frame sur la grille, deux
    # frames arrondissent à la même minute. On garde la plus récente (état le
    # plus à jour) — sinon UNIQUE(match_id, minute) casserait en base.
    by_minute: dict[int, PlayerFrame] = {}
    for frame in _frames(timeline_dto):
        pf = frame.get("participantFrames", {}).get(str(pid))
        if pf is None:
            continue
        pos = pf.get("position") or {}
        by_minute[_frame_minute(frame)] = (PlayerFrame(
            match_id=mid,
            minute=_frame_minute(frame),
            x=int(pos.get("x", 0)),
            y=int(pos.get("y", 0)),
            current_gold=int(pf.get("currentGold", 0)),
            total_gold=int(pf.get("totalGold", 0)),
            cs=int(pf.get("minionsKilled", 0)) + int(pf.get("jungleMinionsKilled", 0)),
            xp=int(pf.get("xp", 0)),
            team_gold_diff=_team_gold_diff(frame, team_by_pid, team),
        ))
    return [by_minute[m] for m in sorted(by_minute)]


def extract_kill_events(timeline_dto: dict, match_dto: dict) -> list[KillEvent]:
    """Tous les CHAMPION_KILL de la partie (règle R1 : kills alliés)."""
    team_by_pid = _team_by_pid(match_dto)
    mid = _match_id(match_dto)
    out: list[KillEvent] = []
    for ev in _iter_events(timeline_dto, "CHAMPION_KILL"):
        killer_id = int(ev.get("killerId", 0))
        pos = ev.get("position") or {}
        out.append(KillEvent(
            match_id=mid,
            ts_ms=int(ev["timestamp"]),
            killer_participant_id=killer_id,
            victim_participant_id=int(ev.get("victimId", 0)),
            killer_team=team_by_pid.get(killer_id) if killer_id else None,  # 0 = exécution
            x=int(pos.get("x", 0)),
            y=int(pos.get("y", 0)),
        ))
    return out


def extract_objective_events(timeline_dto: dict, match_dto: dict) -> list[ObjectiveEvent]:
    """ELITE_MONSTER_KILL (drakes, héraut, Baron)."""
    team_by_pid = _team_by_pid(match_dto)
    mid = _match_id(match_dto)
    out: list[ObjectiveEvent] = []
    for ev in _iter_events(timeline_dto, "ELITE_MONSTER_KILL"):
        killer_id = int(ev.get("killerId", 0))
        killer_team = ev.get("killerTeamId")
        if killer_team is None and killer_id:
            killer_team = team_by_pid.get(killer_id)
        pos = ev.get("position") or {}
        out.append(ObjectiveEvent(
            match_id=mid,
            ts_ms=int(ev["timestamp"]),
            monster_type=ev.get("monsterType", ""),
            monster_sub_type=ev.get("monsterSubType"),
            killer_team=killer_team,
            x=pos.get("x"),
            y=pos.get("y"),
        ))
    return out


def extract_ward_events(timeline_dto: dict, match_dto: dict) -> list[WardEvent]:
    """WARD_PLACED / WARD_KILL — x/y approchés par la position du POSEUR.

    La timeline ne fournit pas la position des wards : pour un PLACED, on
    prend la position du poseur à la frame la plus proche (limitation
    documentée). Pour un KILLED, la position et le poseur restent inconnus ;
    ``team_id`` est l'équipe du tueur.
    """
    team_by_pid = _team_by_pid(match_dto)
    frames = _frames(timeline_dto)
    mid = _match_id(match_dto)
    out: list[WardEvent] = []
    for ev in _iter_events(timeline_dto, "WARD_PLACED", "WARD_KILL"):
        ts = int(ev["timestamp"])
        placed = ev["type"] == "WARD_PLACED"
        actor = int(ev.get("creatorId" if placed else "killerId", 0))
        x = y = None
        if placed and actor:
            frame = _closest_frame(frames, ts)
            if frame is not None:
                pos = _frame_positions(frame).get(actor)
                if pos is not None:
                    x, y = pos
        out.append(WardEvent(
            match_id=mid,
            ts_ms=ts,
            event_type="PLACED" if placed else "KILLED",
            ward_type=ev.get("wardType"),
            creator_participant_id=actor if placed and actor else None,
            team_id=team_by_pid.get(actor) if actor else None,
            x=x,
            y=y,
        ))
    return out


def extract_building_events(timeline_dto: dict, match_dto: dict) -> list[BuildingEvent]:
    """BUILDING_KILL — ``team_id`` = équipe PROPRIÉTAIRE du bâtiment détruit."""
    mid = _match_id(match_dto)
    out: list[BuildingEvent] = []
    for ev in _iter_events(timeline_dto, "BUILDING_KILL"):
        pos = ev.get("position") or {}
        out.append(BuildingEvent(
            match_id=mid,
            ts_ms=int(ev["timestamp"]),
            team_id=int(ev["teamId"]),
            lane=ev.get("laneType"),
            building_type=ev.get("buildingType"),
            tower_type=ev.get("towerType"),
            x=pos.get("x"),
            y=pos.get("y"),
        ))
    return out


def extract_deaths(timeline_dto: dict, match_dto: dict, puuid: str) -> list[Death]:
    """Morts du joueur, enrichies de leur contexte chiffré, ordre chronologique."""
    player = _find_participant(match_dto, puuid)
    pid, team = int(player["participantId"]), int(player["teamId"])
    champ_by_pid = _champion_by_pid(match_dto)
    team_by_pid = _team_by_pid(match_dto)
    frames = _frames(timeline_dto)
    mid = _match_id(match_dto)
    ally_pids = [
        q["participantId"] for q in _participants(match_dto)
        if q["teamId"] == team and q["participantId"] != pid
    ]

    events = [
        ev for ev in _iter_events(timeline_dto, "CHAMPION_KILL")
        if int(ev.get("victimId", 0)) == pid
    ]
    deaths: list[Death] = []
    for index, ev in enumerate(events, start=1):
        ts = int(ev["timestamp"])
        pos = ev.get("position") or {}
        x, y = int(pos.get("x", 0)), int(pos.get("y", 0))

        killer_id = int(ev.get("killerId", 0))
        assist_ids = [int(a) for a in ev.get("assistingParticipantIds") or []]
        if killer_id == 0:
            # Exécution (tour, sbires...) : pas de tueur crédité.
            killer_champion = None
            n_killers = len(assist_ids)
        else:
            killer_champion = champ_by_pid.get(killer_id)
            n_killers = 1 + len(assist_ids)

        # Contexte à la frame la plus proche : or d'équipe + allié le plus proche
        # (position de la mort EXACTE, positions alliées approchées par la frame).
        gold_diff = dist_ally = closest_champ = None
        frame = _closest_frame(frames, ts)
        if frame is not None:
            gold_diff = _team_gold_diff(frame, team_by_pid, team)
            positions = _frame_positions(frame)
            best: tuple[float, int] | None = None
            for ally in ally_pids:
                ally_pos = positions.get(ally)
                if ally_pos is None:
                    continue
                d = math.dist((x, y), ally_pos)
                if best is None or d < best[0]:
                    best = (d, ally)
            if best is not None:
                dist_ally = best[0]
                closest_champ = champ_by_pid.get(best[1])

        received = ev.get("victimDamageReceived")
        deaths.append(Death(
            match_id=mid,
            death_index=index,
            game_ts_ms=ts,
            x=x,
            y=y,
            killer_champion=killer_champion,
            assist_champions=[champ_by_pid.get(a, str(a)) for a in assist_ids],
            n_killers=n_killers,
            gold_diff_at_minute=gold_diff,
            dist_closest_ally=dist_ally,
            closest_ally_champion=closest_champ,
            damage_summary=_damage_summary(received) if received else None,
        ))
    return deaths
