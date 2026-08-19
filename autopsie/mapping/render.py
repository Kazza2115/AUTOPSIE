"""M6 — rendu cartographique (Pillow uniquement, pas de numpy).

Convention de coordonnées : la timeline Riot a son origine en bas à gauche
(base bleue) sur [0, 15000]² ; une image PIL a son origine en haut à gauche.
``game_to_px`` inverse donc l'axe Y.

Si ``assets/map11.png`` (Data Dragon, voir assets.py) est absent, un fond
schématique est dessiné à partir des constantes géométriques de
``constants.py`` : rivière sur l'anti-diagonale, trois couloirs de lanes,
losanges de bases — lisible sans asset externe.
"""
from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

from ..constants import (
    BASE_RADIUS,
    LANE_EDGE_FAR,
    LANE_EDGE_WIDTH,
    MAP_MAX,
    MID_LANE_HALF_WIDTH,
    RIVER_CENTER,
    RIVER_HALF_WIDTH,
)
from ..models import Death

MAP_ASSET_NAME = "map11.png"

# Palette du fond schématique
_BG_COLOR = (26, 31, 38)          # ~#1a1f26
_LANE_COLOR = (44, 52, 64)
_RIVER_COLOR = (36, 66, 92)
_BLUE_BASE_COLOR = (41, 66, 96)
_RED_BASE_COLOR = (92, 42, 48)
_EDGE_COLOR = (58, 66, 80)

# Marqueurs de morts
_MARKER_FILL = (232, 76, 46)      # rouge/orangé lisible
_MARKER_OUTLINE = (255, 232, 208)
_MARKER_TEXT = (255, 250, 244)
_LABEL_FILL = (255, 214, 170)
_LABEL_SHADOW = (10, 10, 12)


def game_to_px(x: float, y: float, size: int) -> tuple[int, int]:
    """Coordonnées jeu [0, 15000]² → pixel image (axe Y inversé).

    (0, 0) → coin bas-gauche ; (15000, 15000) → coin haut-droit.
    Résultat borné à [0, size-1].
    """
    scale = (size - 1) / MAP_MAX
    px = round(x * scale)
    py = round((MAP_MAX - y) * scale)
    px = max(0, min(size - 1, px))
    py = max(0, min(size - 1, py))
    return px, py


def _poly_px(points_game: list[tuple[float, float]], size: int) -> list[tuple[int, int]]:
    """Convertit un polygone en coordonnées jeu vers des pixels."""
    return [game_to_px(x, y, size) for x, y in points_game]


def _draw_schematic(size: int) -> Image.Image:
    """Fond schématique dérivé des constantes géométriques (sans asset)."""
    img = Image.new("RGB", (size, size), _BG_COLOR)
    draw = ImageDraw.Draw(img)

    # Couloirs top (bord gauche + bord haut) et bot (bord bas + bord droit)
    draw.polygon(_poly_px([(0, 0), (LANE_EDGE_WIDTH, 0),
                           (LANE_EDGE_WIDTH, MAP_MAX), (0, MAP_MAX)], size),
                 fill=_LANE_COLOR)
    draw.polygon(_poly_px([(0, LANE_EDGE_FAR), (MAP_MAX, LANE_EDGE_FAR),
                           (MAP_MAX, MAP_MAX), (0, MAP_MAX)], size),
                 fill=_LANE_COLOR)
    draw.polygon(_poly_px([(0, 0), (MAP_MAX, 0),
                           (MAP_MAX, LANE_EDGE_WIDTH), (0, LANE_EDGE_WIDTH)], size),
                 fill=_LANE_COLOR)
    draw.polygon(_poly_px([(LANE_EDGE_FAR, 0), (MAP_MAX, 0),
                           (MAP_MAX, MAP_MAX), (LANE_EDGE_FAR, MAP_MAX)], size),
                 fill=_LANE_COLOR)

    # Couloir mid : bande |x - y| < MID_LANE_HALF_WIDTH le long de la diagonale
    w = MID_LANE_HALF_WIDTH
    draw.polygon(_poly_px([(w, 0), (MAP_MAX, MAP_MAX - w),
                           (MAP_MAX - w, MAP_MAX), (0, w)], size),
                 fill=_LANE_COLOR)

    # Rivière : bande |x + y - RIVER_CENTER| <= RIVER_HALF_WIDTH (anti-diagonale)
    lo = RIVER_CENTER - RIVER_HALF_WIDTH
    hi = RIVER_CENTER + RIVER_HALF_WIDTH
    draw.polygon(_poly_px([(0, lo), (lo, 0),
                           (MAP_MAX, hi - MAP_MAX), (hi - MAP_MAX, MAP_MAX)], size),
                 fill=_RIVER_COLOR)

    # Losanges de bases (coins bleu et rouge, rayon BASE_RADIUS)
    r = BASE_RADIUS
    draw.polygon(_poly_px([(0, 0), (r, 0), (0, r)], size), fill=_BLUE_BASE_COLOR)
    draw.polygon(_poly_px([(MAP_MAX, MAP_MAX), (MAP_MAX - r, MAP_MAX),
                           (MAP_MAX, MAP_MAX - r)], size), fill=_RED_BASE_COLOR)

    # Cadre discret
    draw.rectangle([0, 0, size - 1, size - 1], outline=_EDGE_COLOR, width=1)
    return img


def load_background(assets_dir: Path, size: int = 512) -> Image.Image:
    """Fond de carte : ``assets_dir/map11.png`` si présent, sinon schéma."""
    asset = Path(assets_dir) / MAP_ASSET_NAME
    if asset.is_file():
        with Image.open(asset) as im:
            return im.convert("RGB").resize((size, size), Image.LANCZOS)
    return _draw_schematic(size)


def _load_font(px: int) -> ImageFont.ImageFont | ImageFont.FreeTypeFont:
    """Police par défaut Pillow, redimensionnable si disponible."""
    try:
        return ImageFont.load_default(size=px)
    except TypeError:  # vieux Pillow : police bitmap fixe
        return ImageFont.load_default()


def _text_centered(draw: ImageDraw.ImageDraw, cx: float, cy: float, text: str,
                   font, fill, shadow=None) -> None:
    """Texte centré sur (cx, cy) via textbbox (compatible polices bitmap)."""
    left, top, right, bottom = draw.textbbox((0, 0), text, font=font)
    tx = cx - (right - left) / 2 - left
    ty = cy - (bottom - top) / 2 - top
    if shadow is not None:
        draw.text((tx + 1, ty + 1), text, font=font, fill=shadow)
    draw.text((tx, ty), text, font=font, fill=fill)


def _draw_death_marker(draw: ImageDraw.ImageDraw, death: Death, index: int,
                       size: int, *, radius: int | None = None,
                       highlight: bool = False) -> None:
    """Marqueur circulaire numéroté + libellé minute pour une mort."""
    r = radius if radius is not None else max(7, size // 42)
    cx, cy = game_to_px(death.x, death.y, size)
    if highlight:
        # Halo concentrique pour la mort mise en évidence
        draw.ellipse([cx - 2 * r, cy - 2 * r, cx + 2 * r, cy + 2 * r],
                     outline=_MARKER_FILL, width=max(2, r // 3))
    draw.ellipse([cx - r, cy - r, cx + r, cy + r],
                 fill=_MARKER_FILL, outline=_MARKER_OUTLINE, width=2)
    num_font = _load_font(max(9, int(r * 1.2)))
    _text_centered(draw, cx, cy, str(index), num_font, _MARKER_TEXT)

    # Libellé minute (convention transversale : minute la plus proche)
    minute = (death.game_ts_ms + 30000) // 60000
    label_font = _load_font(max(8, int(r * 1.1)))
    ly = cy - r - max(6, r // 2) - 2
    ly = max(6, ly)  # reste dans l'image près du bord haut
    _text_centered(draw, cx, ly, f"{minute}'", label_font,
                   _LABEL_FILL, shadow=_LABEL_SHADOW)


def render_match_map(deaths: list[Death], assets_dir: Path,
                     size: int = 512) -> Image.Image:
    """Carte de la partie : marqueurs numérotés 1..n + minute par mort."""
    img = load_background(assets_dir, size)
    draw = ImageDraw.Draw(img)
    for i, death in enumerate(deaths, 1):
        _draw_death_marker(draw, death, i, size)
    return img


def render_death_map(death: Death, assets_dir: Path,
                     size: int = 512) -> Image.Image:
    """Carte avec la mort unique mise en évidence (halo + gros marqueur)."""
    img = load_background(assets_dir, size)
    draw = ImageDraw.Draw(img)
    _draw_death_marker(draw, death, death.death_index, size,
                       radius=max(9, size // 32), highlight=True)
    return img


def _heat_lut() -> tuple[list[int], list[int], list[int]]:
    """Palette chaude 0..255 : noir → rouge sombre → rouge → orange → jaune clair."""
    lut_r, lut_g, lut_b = [], [], []
    for v in range(256):
        t = v / 255.0
        if t < 0.35:            # noir → rouge sombre
            k = t / 0.35
            r, g, b = int(170 * k), 0, int(28 * k)
        elif t < 0.65:          # rouge sombre → rouge vif
            k = (t - 0.35) / 0.30
            r, g, b = int(170 + 85 * k), int(40 * k), int(28 * (1 - k))
        elif t < 0.85:          # rouge → orange
            k = (t - 0.65) / 0.20
            r, g, b = 255, int(40 + 140 * k), 0
        else:                   # orange → jaune clair
            k = (t - 0.85) / 0.15
            r, g, b = 255, int(180 + 75 * k), int(150 * k)
        lut_r.append(r)
        lut_g.append(g)
        lut_b.append(b)
    return lut_r, lut_g, lut_b


def render_heatmap(points: list[tuple[int, int]], assets_dir: Path,
                   size: int = 512) -> Image.Image:
    """Heatmap des points (coordonnées jeu) composée sur le fond de carte.

    Accumulation en niveaux de gris (disque par point, flou gaussien),
    normalisation au max, palette chaude par LUT ``point()``, puis
    composite semi-transparent sur le fond.
    """
    from PIL import ImageChops  # local : usage limité à cette fonction

    background = load_background(assets_dir, size)
    if not points:
        return background

    # Accumulation : un disque doux par point, additionné (saturation à 255)
    acc = Image.new("L", (size, size), 0)
    disk_r = max(4, size // 32)
    disk_value = 70  # < 255 : plusieurs points doivent se cumuler
    for gx, gy in points:
        px, py = game_to_px(gx, gy, size)
        layer = Image.new("L", (size, size), 0)
        ImageDraw.Draw(layer).ellipse(
            [px - disk_r, py - disk_r, px + disk_r, py + disk_r],
            fill=disk_value)
        acc = ImageChops.add(acc, layer)

    # Flou gaussien puis normalisation au maximum observé
    acc = acc.filter(ImageFilter.GaussianBlur(radius=max(2, size / 40)))
    _, max_v = acc.getextrema()
    if max_v > 0:
        acc = acc.point([min(255, v * 255 // max_v) for v in range(256)])

    # Palette chaude appliquée canal par canal via LUT
    lut_r, lut_g, lut_b = _heat_lut()
    heat = Image.merge("RGB", (acc.point(lut_r), acc.point(lut_g),
                               acc.point(lut_b)))

    # Composite semi-transparent : alpha proportionnel à l'intensité
    alpha = acc.point([min(210, int(v * 0.85)) for v in range(256)])
    background.paste(heat, (0, 0), alpha)
    return background
