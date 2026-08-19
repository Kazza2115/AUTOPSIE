"""Couche SQLite locale (GDD §8).

Schéma : ``matches``, ``deaths``, ``frames_perso``, ``corrections`` + les
tables d'événements nécessaires au moteur de règles (kills, objectifs,
wards, bâtiments). Une partie ≈ 60-100 lignes : SQLite suffit sans discussion.
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from .models import (
    BuildingEvent,
    Death,
    KillEvent,
    MatchSummary,
    ObjectiveEvent,
    PlayerFrame,
    TagProposal,
    WardEvent,
    tags_from_json,
    tags_to_json,
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS matches (
    match_id            TEXT PRIMARY KEY,
    game_creation_ms    INTEGER NOT NULL,
    patch               TEXT NOT NULL,
    champion            TEXT NOT NULL,
    win                 INTEGER NOT NULL,
    duration_s          INTEGER NOT NULL,
    kills               INTEGER NOT NULL,
    deaths              INTEGER NOT NULL,
    assists             INTEGER NOT NULL,
    cs                  INTEGER NOT NULL,
    cs_min              REAL NOT NULL,
    kp                  REAL NOT NULL,
    dmg_share           REAL NOT NULL,
    vision_score        INTEGER NOT NULL,
    gold                INTEGER NOT NULL,
    role                TEXT NOT NULL,
    team_id             INTEGER NOT NULL,
    participant_id      INTEGER NOT NULL,
    offset_sync         REAL,
    vod_path            TEXT,
    ingested_at         TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS deaths (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    match_id            TEXT NOT NULL REFERENCES matches(match_id) ON DELETE CASCADE,
    death_index         INTEGER NOT NULL,
    game_ts_ms          INTEGER NOT NULL,
    x                   INTEGER NOT NULL,
    y                   INTEGER NOT NULL,
    killer_champion     TEXT,
    assist_champions    TEXT NOT NULL DEFAULT '[]',
    n_killers           INTEGER NOT NULL DEFAULT 1,
    gold_diff_at_minute INTEGER,
    dist_closest_ally   REAL,
    closest_ally_champion TEXT,
    damage_summary      TEXT,
    tags_proposed       TEXT NOT NULL DEFAULT '[]',
    tag_validated       TEXT,
    note                TEXT,
    clip_path           TEXT,
    verdict_ia          TEXT,
    UNIQUE (match_id, death_index)
);

CREATE TABLE IF NOT EXISTS frames_perso (
    match_id        TEXT NOT NULL REFERENCES matches(match_id) ON DELETE CASCADE,
    minute          INTEGER NOT NULL,
    x               INTEGER NOT NULL,
    y               INTEGER NOT NULL,
    current_gold    INTEGER NOT NULL,
    total_gold      INTEGER NOT NULL,
    cs              INTEGER NOT NULL,
    xp              INTEGER NOT NULL,
    team_gold_diff  INTEGER NOT NULL,
    PRIMARY KEY (match_id, minute)
);

CREATE TABLE IF NOT EXISTS kill_events (
    match_id                TEXT NOT NULL REFERENCES matches(match_id) ON DELETE CASCADE,
    ts_ms                   INTEGER NOT NULL,
    killer_participant_id   INTEGER NOT NULL,
    victim_participant_id   INTEGER NOT NULL,
    killer_team             INTEGER,
    x                       INTEGER NOT NULL,
    y                       INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS objective_events (
    match_id        TEXT NOT NULL REFERENCES matches(match_id) ON DELETE CASCADE,
    ts_ms           INTEGER NOT NULL,
    monster_type    TEXT NOT NULL,
    monster_sub_type TEXT,
    killer_team     INTEGER,
    x               INTEGER,
    y               INTEGER
);

CREATE TABLE IF NOT EXISTS ward_events (
    match_id        TEXT NOT NULL REFERENCES matches(match_id) ON DELETE CASCADE,
    ts_ms           INTEGER NOT NULL,
    event_type      TEXT NOT NULL,
    ward_type       TEXT,
    creator_participant_id INTEGER,
    team_id         INTEGER,
    x               INTEGER,
    y               INTEGER
);

CREATE TABLE IF NOT EXISTS building_events (
    match_id        TEXT NOT NULL REFERENCES matches(match_id) ON DELETE CASCADE,
    ts_ms           INTEGER NOT NULL,
    team_id         INTEGER NOT NULL,
    lane            TEXT,
    building_type   TEXT,
    tower_type      TEXT,
    x               INTEGER,
    y               INTEGER
);

CREATE TABLE IF NOT EXISTS corrections (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    death_id        INTEGER NOT NULL REFERENCES deaths(id) ON DELETE CASCADE,
    tag_proposed    TEXT,
    tag_validated   TEXT NOT NULL,
    corrected_at    TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_deaths_match ON deaths(match_id);
CREATE INDEX IF NOT EXISTS idx_kills_match ON kill_events(match_id);
CREATE INDEX IF NOT EXISTS idx_matches_date ON matches(game_creation_ms);
"""


def connect(path: Path | str) -> sqlite3.Connection:
    """Ouvre (et initialise si besoin) la base. ``:memory:`` accepté en test."""
    if str(path) != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA)
    return conn


# ---------------------------------------------------------------------------
# Écriture
# ---------------------------------------------------------------------------

def match_exists(conn: sqlite3.Connection, match_id: str) -> bool:
    row = conn.execute("SELECT 1 FROM matches WHERE match_id = ?", (match_id,)).fetchone()
    return row is not None


def upsert_match(conn: sqlite3.Connection, m: MatchSummary) -> None:
    conn.execute(
        """INSERT INTO matches (match_id, game_creation_ms, patch, champion, win,
               duration_s, kills, deaths, assists, cs, cs_min, kp, dmg_share,
               vision_score, gold, role, team_id, participant_id, offset_sync, vod_path)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(match_id) DO UPDATE SET
               game_creation_ms = excluded.game_creation_ms,
               patch = excluded.patch,
               champion = excluded.champion,
               win = excluded.win,
               duration_s = excluded.duration_s,
               kills = excluded.kills,
               deaths = excluded.deaths,
               assists = excluded.assists,
               cs = excluded.cs,
               cs_min = excluded.cs_min,
               kp = excluded.kp,
               dmg_share = excluded.dmg_share,
               vision_score = excluded.vision_score,
               gold = excluded.gold,
               role = excluded.role,
               team_id = excluded.team_id,
               participant_id = excluded.participant_id,
               offset_sync = COALESCE(excluded.offset_sync, matches.offset_sync),
               vod_path = COALESCE(excluded.vod_path, matches.vod_path)""",
        (m.match_id, m.game_creation_ms, m.patch, m.champion, int(m.win),
         m.duration_s, m.kills, m.deaths, m.assists, m.cs, m.cs_min, m.kp,
         m.dmg_share, m.vision_score, m.gold, m.role, m.team_id,
         m.participant_id, m.offset_sync, m.vod_path),
    )
    conn.commit()


def replace_deaths(conn: sqlite3.Connection, match_id: str, deaths: list[Death]) -> None:
    """Ré-ingestion idempotente : préserve les validations humaines par index."""
    old = {
        r["death_index"]: r
        for r in conn.execute(
            "SELECT death_index, tag_validated, note FROM deaths WHERE match_id = ?",
            (match_id,),
        )
    }
    conn.execute("DELETE FROM deaths WHERE match_id = ?", (match_id,))
    for d in deaths:
        prev = old.get(d.death_index)
        tag_validated = d.tag_validated or (prev["tag_validated"] if prev else None)
        note = d.note or (prev["note"] if prev else None)
        conn.execute(
            """INSERT INTO deaths (match_id, death_index, game_ts_ms, x, y,
                   killer_champion, assist_champions, n_killers,
                   gold_diff_at_minute, dist_closest_ally, closest_ally_champion,
                   damage_summary, tags_proposed, tag_validated, note,
                   clip_path, verdict_ia)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (d.match_id, d.death_index, d.game_ts_ms, d.x, d.y,
             d.killer_champion, json.dumps(d.assist_champions, ensure_ascii=False),
             d.n_killers, d.gold_diff_at_minute, d.dist_closest_ally,
             d.closest_ally_champion,
             json.dumps(d.damage_summary, ensure_ascii=False) if d.damage_summary else None,
             tags_to_json(d.tags_proposed), tag_validated, note,
             d.clip_path, d.verdict_ia),
        )
    conn.commit()


def update_death_tags(conn: sqlite3.Connection, death_id: int, tags: list[TagProposal]) -> None:
    conn.execute(
        "UPDATE deaths SET tags_proposed = ? WHERE id = ?",
        (tags_to_json(tags), death_id),
    )
    conn.commit()


def _replace_rows(conn, table: str, match_id: str, rows: list[tuple], cols: str, n: int) -> None:
    conn.execute(f"DELETE FROM {table} WHERE match_id = ?", (match_id,))
    if rows:
        marks = ",".join(["?"] * n)
        conn.executemany(f"INSERT INTO {table} ({cols}) VALUES ({marks})", rows)
    conn.commit()


def replace_frames(conn, match_id: str, frames: list[PlayerFrame]) -> None:
    _replace_rows(conn, "frames_perso", match_id,
        [(f.match_id, f.minute, f.x, f.y, f.current_gold, f.total_gold, f.cs,
          f.xp, f.team_gold_diff) for f in frames],
        "match_id, minute, x, y, current_gold, total_gold, cs, xp, team_gold_diff", 9)


def replace_kill_events(conn, match_id: str, events: list[KillEvent]) -> None:
    _replace_rows(conn, "kill_events", match_id,
        [(e.match_id, e.ts_ms, e.killer_participant_id, e.victim_participant_id,
          e.killer_team, e.x, e.y) for e in events],
        "match_id, ts_ms, killer_participant_id, victim_participant_id, killer_team, x, y", 7)


def replace_objective_events(conn, match_id: str, events: list[ObjectiveEvent]) -> None:
    _replace_rows(conn, "objective_events", match_id,
        [(e.match_id, e.ts_ms, e.monster_type, e.monster_sub_type,
          e.killer_team, e.x, e.y) for e in events],
        "match_id, ts_ms, monster_type, monster_sub_type, killer_team, x, y", 7)


def replace_ward_events(conn, match_id: str, events: list[WardEvent]) -> None:
    _replace_rows(conn, "ward_events", match_id,
        [(e.match_id, e.ts_ms, e.event_type, e.ward_type,
          e.creator_participant_id, e.team_id, e.x, e.y) for e in events],
        "match_id, ts_ms, event_type, ward_type, creator_participant_id, team_id, x, y", 8)


def replace_building_events(conn, match_id: str, events: list[BuildingEvent]) -> None:
    _replace_rows(conn, "building_events", match_id,
        [(e.match_id, e.ts_ms, e.team_id, e.lane, e.building_type,
          e.tower_type, e.x, e.y) for e in events],
        "match_id, ts_ms, team_id, lane, building_type, tower_type, x, y", 8)


def validate_death(conn, death_id: int, tag: str, note: str | None = None) -> None:
    """Validation humaine d'un tag ; journalise la correction si désaccord."""
    row = conn.execute(
        "SELECT tags_proposed FROM deaths WHERE id = ?", (death_id,)
    ).fetchone()
    if row is None:
        raise KeyError(f"mort inconnue : {death_id}")
    proposed = tags_from_json(row["tags_proposed"])
    top = proposed[0].tag if proposed else None
    conn.execute(
        "UPDATE deaths SET tag_validated = ?, note = COALESCE(?, note) WHERE id = ?",
        (tag, note, death_id),
    )
    if top != tag:
        conn.execute(
            "INSERT INTO corrections (death_id, tag_proposed, tag_validated) VALUES (?,?,?)",
            (death_id, top, tag),
        )
    conn.commit()


# ---------------------------------------------------------------------------
# Lecture
# ---------------------------------------------------------------------------

def _row_to_match(r: sqlite3.Row) -> MatchSummary:
    return MatchSummary(
        match_id=r["match_id"], game_creation_ms=r["game_creation_ms"],
        patch=r["patch"], champion=r["champion"], win=bool(r["win"]),
        duration_s=r["duration_s"], kills=r["kills"], deaths=r["deaths"],
        assists=r["assists"], cs=r["cs"], cs_min=r["cs_min"], kp=r["kp"],
        dmg_share=r["dmg_share"], vision_score=r["vision_score"],
        gold=r["gold"], role=r["role"], team_id=r["team_id"],
        participant_id=r["participant_id"], offset_sync=r["offset_sync"],
        vod_path=r["vod_path"],
    )


def _row_to_death(r: sqlite3.Row) -> Death:
    return Death(
        match_id=r["match_id"], death_index=r["death_index"],
        game_ts_ms=r["game_ts_ms"], x=r["x"], y=r["y"],
        killer_champion=r["killer_champion"],
        assist_champions=json.loads(r["assist_champions"]),
        n_killers=r["n_killers"],
        gold_diff_at_minute=r["gold_diff_at_minute"],
        dist_closest_ally=r["dist_closest_ally"],
        closest_ally_champion=r["closest_ally_champion"],
        damage_summary=json.loads(r["damage_summary"]) if r["damage_summary"] else None,
        tags_proposed=tags_from_json(r["tags_proposed"]),
        tag_validated=r["tag_validated"], note=r["note"],
        clip_path=r["clip_path"], verdict_ia=r["verdict_ia"], id=r["id"],
    )


def list_matches(conn, limit: int | None = None) -> list[MatchSummary]:
    q = "SELECT * FROM matches ORDER BY game_creation_ms DESC"
    if limit:
        q += f" LIMIT {int(limit)}"
    return [_row_to_match(r) for r in conn.execute(q)]


def get_match(conn, match_id: str) -> MatchSummary | None:
    r = conn.execute("SELECT * FROM matches WHERE match_id = ?", (match_id,)).fetchone()
    return _row_to_match(r) if r else None


def list_deaths(conn, match_id: str | None = None) -> list[Death]:
    if match_id:
        rows = conn.execute(
            "SELECT * FROM deaths WHERE match_id = ? ORDER BY death_index", (match_id,))
    else:
        rows = conn.execute(
            """SELECT d.* FROM deaths d JOIN matches m ON m.match_id = d.match_id
               ORDER BY m.game_creation_ms DESC, d.death_index""")
    return [_row_to_death(r) for r in rows]


def get_death(conn, death_id: int) -> Death | None:
    r = conn.execute("SELECT * FROM deaths WHERE id = ?", (death_id,)).fetchone()
    return _row_to_death(r) if r else None


def all_death_points(conn, last_n_matches: int | None = None) -> list[tuple[int, int]]:
    """Points (x, y) des morts, pour la heatmap cumulée (M6)."""
    if last_n_matches:
        rows = conn.execute(
            """SELECT d.x, d.y FROM deaths d
               WHERE d.match_id IN (
                   SELECT match_id FROM matches
                   ORDER BY game_creation_ms DESC LIMIT ?)""",
            (last_n_matches,))
    else:
        rows = conn.execute("SELECT x, y FROM deaths")
    return [(r["x"], r["y"]) for r in rows]


def kill_events_for(conn, match_id: str) -> list[KillEvent]:
    return [KillEvent(match_id=r["match_id"], ts_ms=r["ts_ms"],
                      killer_participant_id=r["killer_participant_id"],
                      victim_participant_id=r["victim_participant_id"],
                      killer_team=r["killer_team"], x=r["x"], y=r["y"])
            for r in conn.execute(
                "SELECT * FROM kill_events WHERE match_id = ? ORDER BY ts_ms", (match_id,))]


def objective_events_for(conn, match_id: str) -> list["ObjectiveEvent"]:
    return [ObjectiveEvent(match_id=r["match_id"], ts_ms=r["ts_ms"],
                           monster_type=r["monster_type"],
                           monster_sub_type=r["monster_sub_type"],
                           killer_team=r["killer_team"], x=r["x"], y=r["y"])
            for r in conn.execute(
                "SELECT * FROM objective_events WHERE match_id = ? ORDER BY ts_ms", (match_id,))]


def ward_events_for(conn, match_id: str) -> list[WardEvent]:
    return [WardEvent(match_id=r["match_id"], ts_ms=r["ts_ms"],
                      event_type=r["event_type"], ward_type=r["ward_type"],
                      creator_participant_id=r["creator_participant_id"],
                      team_id=r["team_id"], x=r["x"], y=r["y"])
            for r in conn.execute(
                "SELECT * FROM ward_events WHERE match_id = ? ORDER BY ts_ms", (match_id,))]


def building_events_for(conn, match_id: str) -> list[BuildingEvent]:
    return [BuildingEvent(match_id=r["match_id"], ts_ms=r["ts_ms"],
                          team_id=r["team_id"], lane=r["lane"],
                          building_type=r["building_type"],
                          tower_type=r["tower_type"], x=r["x"], y=r["y"])
            for r in conn.execute(
                "SELECT * FROM building_events WHERE match_id = ? ORDER BY ts_ms", (match_id,))]


def frames_for(conn, match_id: str) -> list[PlayerFrame]:
    return [PlayerFrame(match_id=r["match_id"], minute=r["minute"], x=r["x"],
                        y=r["y"], current_gold=r["current_gold"],
                        total_gold=r["total_gold"], cs=r["cs"], xp=r["xp"],
                        team_gold_diff=r["team_gold_diff"])
            for r in conn.execute(
                "SELECT * FROM frames_perso WHERE match_id = ? ORDER BY minute", (match_id,))]


# ---------------------------------------------------------------------------
# KPI (GDD §1 : cibles ≤5 morts, ≥7,3 CS/min, ≥55 % KP)
# ---------------------------------------------------------------------------

def kpi_summary(conn, last_n: int | None = None) -> dict:
    matches = list_matches(conn, limit=last_n)
    if not matches:
        return {"n_matches": 0}
    n = len(matches)
    half = max(1, n // 2)
    recent, older = matches[:half], matches[half:]

    def avg(ms, attr):
        return sum(getattr(m, attr) for m in ms) / len(ms) if ms else None

    return {
        "n_matches": n,
        "winrate": sum(1 for m in matches if m.win) / n,
        "avg_deaths": avg(matches, "deaths"),
        "avg_cs_min": avg(matches, "cs_min"),
        "avg_kp": avg(matches, "kp"),
        "avg_dmg_share": avg(matches, "dmg_share"),
        "avg_vision": avg(matches, "vision_score"),
        "deaths_trend": (avg(recent, "deaths") or 0) - (avg(older, "deaths") or 0)
        if older else None,  # < 0 = tendance descendante (bien)
    }


def tag_counts(conn) -> dict[str, int]:
    """Distribution des tags (validé prioritaire, sinon meilleur tag proposé)."""
    counts: dict[str, int] = {}
    for d in list_deaths(conn):
        tag = d.tag_validated or (d.tags_proposed[0].tag if d.tags_proposed else None)
        if tag:
            counts[tag] = counts.get(tag, 0) + 1
    return dict(sorted(counts.items(), key=lambda kv: -kv[1]))
