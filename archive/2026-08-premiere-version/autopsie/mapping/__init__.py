"""M6 — cartographie : rendu Pillow des morts et heatmaps (GDD §M6)."""
from .assets import fetch_map_background
from .render import (
    game_to_px,
    load_background,
    render_death_map,
    render_heatmap,
    render_match_map,
)

__all__ = [
    "fetch_map_background",
    "game_to_px",
    "load_background",
    "render_death_map",
    "render_heatmap",
    "render_match_map",
]
