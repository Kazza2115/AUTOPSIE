"""M3 — Synchronisation VOD/partie (stub V1, GDD §5).

Un seul livrable : ``offset_s``, le décalage entre l'horloge du jeu et le
timestamp de la VOD (``ts_vod = offset_s + ts_jeu``), stocké dans
``matches.offset_sync`` et consommé par M4 (``autopsie.clip``).
"""
from __future__ import annotations

from pathlib import Path

from ..config import Settings


class OffsetCalibrator:
    """Calcule l'offset VOD ↔ horloge de jeu (NON IMPLÉMENTÉ — V1).

    Algorithme prévu (GDD §5, mitigation du risque M3) :

    1. **Calibration unique** : l'utilisateur encadre une fois la ROI de
       l'horloge du HUD (l'échelle varie selon ses réglages) ; la ROI est
       persistée dans la config.
    2. **Lecture de l'horloge** : sur une frame donnée, template matching
       (OpenCV) des glyphes 0-9 dans la ROI → temps de jeu ``MM:SS``.
    3. **Offset médian** : échantillonner ~10 frames réparties dans la VOD,
       calculer ``offset = ts_vod - ts_jeu`` pour chacune, retenir la
       MÉDIANE (robuste aux mauvaises lectures).
    4. **Garde-fou** : si les offsets divergent (> quelques secondes), la
       partie a probablement été mise en pause → offset constant invalide,
       fallback saisie manuelle.
    """

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def calibrate(self, vod_path: Path | str) -> float:
        """Renvoie l'offset (s) tel que ``ts_vod = offset + ts_jeu``."""
        raise NotImplementedError("M3 prévu en V1 — voir la docstring de la classe")


__all__ = ["OffsetCalibrator"]
