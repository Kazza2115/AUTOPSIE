"""Calendrier des spawns d'objectifs, dérivé des ELITE_MONSTER_KILL (M5).

Dérivation (constantes de ``constants.py``, patch-dépendantes, assumé) :
- DRAGON : premier spawn à DRAGON_FIRST_SPAWN_S, puis chaque kill à t →
  re-spawn à t + DRAGON_RESPAWN_S ;
- BARON_NASHOR : premier à BARON_FIRST_SPAWN_S, re-spawn kill + BARON_RESPAWN_S ;
- RIFTHERALD : spawns fixes HERALD_SPAWN_TIMES_S (pas de re-spawn dérivé).
Seuls les spawns strictement avant la fin de partie sont retenus.
"""
from __future__ import annotations

from ..constants import (
    BARON_FIRST_SPAWN_S,
    BARON_RESPAWN_S,
    DRAGON_FIRST_SPAWN_S,
    DRAGON_RESPAWN_S,
    HERALD_SPAWN_TIMES_S,
)
from ..models import ObjectiveEvent


def derive_spawns(
    objective_events: list[ObjectiveEvent], duration_s: int
) -> list[tuple[int, str]]:
    """[(ts_ms, "DRAGON"|"RIFTHERALD"|"BARON_NASHOR"), ...] trié par temps."""
    duration_ms = duration_s * 1000
    spawns: list[tuple[int, str]] = []

    def add(ts_ms: int, kind: str) -> None:
        if ts_ms < duration_ms:
            spawns.append((ts_ms, kind))

    add(DRAGON_FIRST_SPAWN_S * 1000, "DRAGON")
    add(BARON_FIRST_SPAWN_S * 1000, "BARON_NASHOR")
    for t_s in HERALD_SPAWN_TIMES_S:
        add(t_s * 1000, "RIFTHERALD")
    for ev in objective_events:
        if ev.monster_type == "DRAGON":
            add(ev.ts_ms + DRAGON_RESPAWN_S * 1000, "DRAGON")
        elif ev.monster_type == "BARON_NASHOR":
            add(ev.ts_ms + BARON_RESPAWN_S * 1000, "BARON_NASHOR")
    return sorted(spawns)


def spawns_in_window(
    spawns: list[tuple[int, str]], start_ms: int, end_ms: int
) -> list[tuple[int, str]]:
    """Spawns dans la fenêtre [start_ms, end_ms] (bornes incluses)."""
    return [(ts, kind) for ts, kind in spawns if start_ms <= ts <= end_ms]
