"""M7 — Verdict IA (stub V1.5, GDD §5) : analyse multimodale d'une mort.

5-8 frames du clip + contexte chiffré → diagnostic via l'API Claude
(vision). Optionnel par mort (bouton « demander le verdict »), ~quelques
centimes par partie.
"""
from __future__ import annotations

from ..config import Settings
from ..models import Death

# Prompt V1.5 — rempli via str.format() avec le contexte chiffré de la mort
# (db) puis envoyé avec les frames extraites du clip (M4).
VERDICT_PROMPT_TEMPLATE = """\
Tu es un coach League of Legends spécialisé ADC (niveau Émeraude → Diamant).
Voici {n_frames} frames vidéo couvrant les ~20 secondes précédant une mort de
{champion} (le joueur analysé), et son contexte chiffré tiré de l'API Riot :

- Minute de jeu : {minute} · zone de la carte : {zone}
- Tué par : {killer} (assists : {assists}) — {n_killers} ennemi(s) crédité(s)
- Dégâts reçus par source : {damage_summary}
- Or d'équipe au moment de la mort : {gold_diff:+d} (positif = son équipe devant)
- Allié le plus proche : {closest_ally} à {dist_closest_ally} unités
- Tags proposés par le moteur de règles : {tags_proposed}

À partir des FRAMES (positionnement, sorts, timing) et du CONTEXTE CHIFFRÉ,
rends un verdict en français, concis et actionnable :

1. **Diagnostic** (2-3 phrases) : la cause racine de cette mort — décision
   (position, timing, cible) ou exécution (esquive, sorts, burst subi) ?
2. **Tag retenu** : le plus juste parmi {all_tags}, avec ta confiance (0-1).
   Dis explicitement si tu contredis le moteur de règles, et pourquoi.
3. **Correction** : LA chose à faire différemment la prochaine fois, en une
   phrase impérative.

Ne réinvente pas les statistiques : le contexte chiffré fait foi ; les frames
servent à juger ce que la data ne voit pas (burst vs petit feu, skillshots).
"""


class VerdictClient:
    """Client API Claude pour le verdict par mort (NON IMPLÉMENTÉ — V1.5).

    Prévu : extraction de 5-8 frames du clip (M4), assemblage du prompt
    ``VERDICT_PROMPT_TEMPLATE`` avec le contexte chiffré, appel vision,
    verdict stocké dans ``deaths.verdict_ia``.
    """

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def request_verdict(self, death: Death, frame_paths: list[str]) -> str:
        """Renvoie le verdict IA (texte) pour une mort donnée."""
        raise NotImplementedError("M7 prévu en V1.5 — voir la docstring de la classe")


__all__ = ["VERDICT_PROMPT_TEMPLATE", "VerdictClient"]
