"""Constantes de jeu : carte, tours, objectifs, timers, tags.

Coordonnées de la timeline match-v5 : origine en bas à gauche (base bleue),
bornes réelles ~[-120, 14870] × [-120, 14980]. On travaille sur [0, 15000].

Les positions des tours et des fosses d'objectifs viennent des données
communautaires (fichiers du jeu) : précises à quelques dizaines d'unités,
largement suffisant pour des seuils de 900-2500 unités, et recalibrables.
"""
from __future__ import annotations

MAP_MIN = 0
MAP_MAX = 15000

BLUE_TEAM = 100
RED_TEAM = 200

# ---------------------------------------------------------------------------
# Tags du moteur de règles (GDD §6)
# ---------------------------------------------------------------------------
TAG_FIGHT_SANS_ENJEU = "Fight sans enjeu"
TAG_FACECHECK = "Facecheck / vision"
TAG_PRE_OBJECTIF = "Position pré-objectif"
TAG_DIVE = "Dive / gank subi"
TAG_OVERSTAY = "Une vague de trop"
TAG_MISPLAY = "Misplay mécanique"  # majoritairement manuel / IA (M7)

ALL_TAGS = [
    TAG_FIGHT_SANS_ENJEU,
    TAG_FACECHECK,
    TAG_PRE_OBJECTIF,
    TAG_DIVE,
    TAG_OVERSTAY,
    TAG_MISPLAY,
]

# ---------------------------------------------------------------------------
# Tours : (lane, tier, x, y) — tier 1 = extérieure, 2 = inner, 3 = inhibiteur,
# 4 = nexus. Clé = teamId propriétaire.
# ---------------------------------------------------------------------------
TOWERS: dict[int, list[tuple[str, int, int, int]]] = {
    BLUE_TEAM: [
        ("TOP", 1, 981, 10441),
        ("TOP", 2, 1512, 6699),
        ("TOP", 3, 1169, 4287),
        ("MID", 1, 5846, 6396),
        ("MID", 2, 5048, 4812),
        ("MID", 3, 3651, 3696),
        ("BOT", 1, 10504, 1029),
        ("BOT", 2, 6919, 1483),
        ("BOT", 3, 4281, 1253),
        ("NEXUS", 4, 1748, 2270),
        ("NEXUS", 4, 2177, 1807),
    ],
    RED_TEAM: [
        ("TOP", 1, 4318, 13875),
        ("TOP", 2, 7943, 13411),
        ("TOP", 3, 10481, 13650),
        ("MID", 1, 8955, 8510),
        ("MID", 2, 9767, 10113),
        ("MID", 3, 11134, 11207),
        ("BOT", 1, 13866, 4505),
        ("BOT", 2, 13327, 8226),
        ("BOT", 3, 13624, 10572),
        ("NEXUS", 4, 12611, 13084),
        ("NEXUS", 4, 13052, 12612),
    ],
}

# ---------------------------------------------------------------------------
# Objectifs : centres des fosses
# ---------------------------------------------------------------------------
DRAGON_PIT = (9866, 4414)
BARON_PIT = (4952, 10387)  # fosse commune Baron / Héraut

OBJECTIVE_PITS = {
    "DRAGON": DRAGON_PIT,
    "BARON_NASHOR": BARON_PIT,
    "RIFTHERALD": BARON_PIT,
}

# ---------------------------------------------------------------------------
# Timers de spawn (secondes de jeu) — dépendants du patch, à ajuster si Riot
# change les règles. Utilisés par rules/spawns.py pour dériver le calendrier
# des spawns à partir des ELITE_MONSTER_KILL de la timeline.
# ---------------------------------------------------------------------------
DRAGON_FIRST_SPAWN_S = 300     # 5:00
DRAGON_RESPAWN_S = 300         # 5 min après un kill
HERALD_SPAWN_TIMES_S = [480]   # 8:00, spawn unique (saisons récentes)
BARON_FIRST_SPAWN_S = 1200     # 20:00
BARON_RESPAWN_S = 360          # 6 min après un kill

# ---------------------------------------------------------------------------
# Géométrie de la carte (heuristique documentée dans ARCHITECTURE.md §Géométrie)
# La rivière suit l'anti-diagonale x + y ≈ RIVER_CENTER.
# ---------------------------------------------------------------------------
RIVER_CENTER = 14800
RIVER_HALF_WIDTH = 1000
LANE_EDGE_WIDTH = 1800     # couloirs top (gauche/haut) et bot (bas/droite)
LANE_EDGE_FAR = 13200      # bord opposé des couloirs top/bot
MID_LANE_HALF_WIDTH = 1400  # |x - y| < 1400 → couloir mid
BASE_RADIUS = 3200          # zones de base autour de (0,0) et (15000,15000)

# Cibles du joueur (GDD §1) — affichées dans les rapports
TARGET_MAX_DEATHS = 5
TARGET_CS_MIN = 7.3
TARGET_KP = 0.55
