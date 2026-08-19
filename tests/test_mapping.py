"""Tests M6 — rendu cartographique Pillow (aucun réseau, aucun asset requis)."""
from __future__ import annotations

from pathlib import Path

import pytest
from PIL import Image

from autopsie.mapping import (
    game_to_px,
    load_background,
    render_death_map,
    render_heatmap,
    render_match_map,
)
from autopsie.models import Death
from tests.factories import _CHAMPS, DEMO_DEATHS, DEMO_MATCH_ID

SIZE = 512


@pytest.fixture()
def assets_dir(tmp_path: Path) -> Path:
    """Répertoire d'assets vide : force le fond schématique."""
    d = tmp_path / "assets"
    d.mkdir()
    return d


def _demo_death_objects() -> list[Death]:
    """Les 6 morts du scénario demo (tests/factories.py DEMO_DEATHS)."""
    deaths = []
    for i, (ts, killer, assists, x, y, _dmg) in enumerate(DEMO_DEATHS, 1):
        deaths.append(Death(
            match_id=DEMO_MATCH_ID, death_index=i, game_ts_ms=ts, x=x, y=y,
            killer_champion=_CHAMPS[killer],
            assist_champions=[_CHAMPS[a] for a in assists],
            n_killers=1 + len(assists),
        ))
    return deaths


def _mean_luma(img: Image.Image, cx: int, cy: int, half: int = 20) -> float:
    """Intensité moyenne (luminance) d'une boîte locale centrée sur (cx, cy)."""
    box = img.convert("L").crop((max(0, cx - half), max(0, cy - half),
                                 min(img.width, cx + half),
                                 min(img.height, cy + half)))
    data = box.tobytes()
    return sum(data) / len(data)


# ---------------------------------------------------------------------------
# game_to_px
# ---------------------------------------------------------------------------

def test_game_to_px_bottom_left_corner():
    # (0, 0) jeu = coin BAS-gauche image (axe Y inversé)
    px, py = game_to_px(0, 0, SIZE)
    assert px == 0
    assert abs(py - (SIZE - 1)) <= 1


def test_game_to_px_top_right_corner():
    # (15000, 15000) jeu = coin HAUT-droit image
    px, py = game_to_px(15000, 15000, SIZE)
    assert abs(px - (SIZE - 1)) <= 1
    assert py == 0


def test_game_to_px_center_and_clamping():
    px, py = game_to_px(7500, 7500, SIZE)
    assert abs(px - SIZE // 2) <= 1
    assert abs(py - SIZE // 2) <= 1
    # Coordonnées hors carte (jitter réel ~[-120, 14980]) : bornées à l'image
    assert game_to_px(-120, -120, SIZE) == (0, SIZE - 1)
    assert game_to_px(15200, 15200, SIZE) == (SIZE - 1, 0)


# ---------------------------------------------------------------------------
# load_background
# ---------------------------------------------------------------------------

def test_load_background_schematic_without_asset(assets_dir: Path):
    img = load_background(assets_dir, SIZE)
    assert img.mode in ("RGB", "RGBA")
    assert img.size == (SIZE, SIZE)
    # Le schéma n'est pas uniforme : rivière/lanes/bases distinctes du fond
    colors = {img.getpixel(p) for p in [(5, 5), (SIZE // 2, SIZE // 2),
                                        (10, SIZE - 10), (SIZE - 10, 10)]}
    assert len(colors) >= 2


def test_load_background_uses_asset_when_present(tmp_path: Path):
    Image.new("RGB", (64, 64), (10, 200, 10)).save(tmp_path / "map11.png")
    img = load_background(tmp_path, 256)
    assert img.mode == "RGB"
    assert img.size == (256, 256)
    r, g, b = img.getpixel((128, 128))
    assert g > r and g > b  # l'asset vert a bien été chargé et redimensionné


def test_load_background_custom_size(assets_dir: Path):
    img = load_background(assets_dir, 300)
    assert img.size == (300, 300)


# ---------------------------------------------------------------------------
# render_match_map / render_death_map
# ---------------------------------------------------------------------------

def test_render_match_map_demo_deaths_differs_from_background(assets_dir: Path):
    deaths = _demo_death_objects()
    img = render_match_map(deaths, assets_dir, SIZE)
    bg = load_background(assets_dir, SIZE)
    assert img.mode in ("RGB", "RGBA")
    assert img.size == (SIZE, SIZE)
    assert img.tobytes() != bg.tobytes()


def test_render_match_map_marker_at_death_position(assets_dir: Path):
    deaths = _demo_death_objects()
    img = render_match_map(deaths, assets_dir, SIZE)
    bg = load_background(assets_dir, SIZE)
    # Autour de chaque mort, des pixels ont changé (marqueur dessiné)
    for d in deaths:
        cx, cy = game_to_px(d.x, d.y, SIZE)
        assert _mean_luma(img, cx, cy, half=10) != pytest.approx(
            _mean_luma(bg, cx, cy, half=10))


def test_render_match_map_empty_list_no_exception(assets_dir: Path):
    img = render_match_map([], assets_dir, SIZE)
    assert img.size == (SIZE, SIZE)


def test_render_death_map_highlights_single_death(assets_dir: Path):
    death = _demo_death_objects()[0]
    img = render_death_map(death, assets_dir, SIZE)
    bg = load_background(assets_dir, SIZE)
    assert img.mode in ("RGB", "RGBA")
    assert img.size == (SIZE, SIZE)
    assert img.tobytes() != bg.tobytes()
    cx, cy = game_to_px(death.x, death.y, SIZE)
    assert _mean_luma(img, cx, cy) != pytest.approx(_mean_luma(bg, cx, cy))


# ---------------------------------------------------------------------------
# render_heatmap
# ---------------------------------------------------------------------------

def _hotspot_points(n: int = 30) -> list[tuple[int, int]]:
    """30 points déterministes concentrés autour de (10300, 1100)."""
    pts = []
    for i in range(n):
        dx = ((i * 37) % 11 - 5) * 60   # jitter ±300 unités
        dy = ((i * 53) % 11 - 5) * 60
        pts.append((10300 + dx, 1100 + dy))
    return pts


def test_render_heatmap_hot_near_cluster_cold_in_empty_corner(assets_dir: Path):
    img = render_heatmap(_hotspot_points(), assets_dir, SIZE)
    assert img.mode in ("RGB", "RGBA")
    assert img.size == (SIZE, SIZE)

    hot_px = game_to_px(10300, 1100, SIZE)
    cold_px = game_to_px(3000, 5500, SIZE)   # jungle bleue, aucun point
    hot = _mean_luma(img, *hot_px)
    cold = _mean_luma(img, *cold_px)
    assert hot > cold + 30, f"hotspot {hot:.1f} vs coin vide {cold:.1f}"

    # Et nettement plus chaud que le fond nu au même endroit
    bg = load_background(assets_dir, SIZE)
    assert hot > _mean_luma(bg, *hot_px) + 30


def test_render_heatmap_zero_points_no_exception(assets_dir: Path):
    img = render_heatmap([], assets_dir, SIZE)
    assert img.mode in ("RGB", "RGBA")
    assert img.size == (SIZE, SIZE)


def test_render_heatmap_custom_size(assets_dir: Path):
    img = render_heatmap(_hotspot_points(10), assets_dir, 256)
    assert img.size == (256, 256)


# ---------------------------------------------------------------------------
# assets.py — jamais de réseau dans les tests : import + garde-fous seulement
# ---------------------------------------------------------------------------

def test_fetch_map_background_importable_and_lazy():
    from autopsie.mapping import assets

    assert callable(assets.fetch_map_background)
    assert "ddragon.leagueoflegends.com" in assets.DDRAGON_VERSIONS_URL


def test_fetch_map_background_short_circuits_on_existing_file(tmp_path: Path):
    # Fichier déjà présent → retour immédiat, AUCUNE requête réseau
    from autopsie.mapping.assets import fetch_map_background

    existing = tmp_path / "map11.png"
    existing.write_bytes(b"fake png")
    assert fetch_map_background(tmp_path) == existing
