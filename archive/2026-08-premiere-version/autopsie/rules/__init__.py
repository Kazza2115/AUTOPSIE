"""M5 — moteur de règles : géométrie, spawns, contexte, tagging (GDD §6)."""
from .context import RuleContext, build_context
from .engine import tag_all_deaths, tag_death
from .geometry import (
    dist,
    dist_nearest_own_tower,
    is_deep_enemy_lane,
    is_enemy_jungle,
    is_enemy_territory,
    standing_towers,
    zone_of,
)
from .spawns import derive_spawns, spawns_in_window

__all__ = [
    "RuleContext",
    "build_context",
    "tag_all_deaths",
    "tag_death",
    "dist",
    "dist_nearest_own_tower",
    "is_deep_enemy_lane",
    "is_enemy_jungle",
    "is_enemy_territory",
    "standing_towers",
    "zone_of",
    "derive_spawns",
    "spawns_in_window",
]
