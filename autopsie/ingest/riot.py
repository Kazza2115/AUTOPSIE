"""Wrapper IO fin autour de riotwatcher (M1, couche réseau).

Import PARESSEUX de riotwatcher (dans les méthodes, jamais au niveau
module) : les tests restent importables et hors-ligne. La gestion des
erreurs HTTP (404 → ApiError, 429 → retry automatique) est laissée à
riotwatcher ; ce wrapper n'ajoute aucune logique réseau.
"""
from __future__ import annotations

from ..config import Settings


class RiotIngestor:
    """Client minimal account-v1 + match-v5 pour le joueur configuré."""

    def __init__(self, settings: Settings):
        self.settings = settings
        self._account = None        # RiotWatcher (account-v1), créé à la demande
        self._lol = None            # LolWatcher (match-v5), créé à la demande
        self._puuid: str | None = None

    # -- fabriques paresseuses ----------------------------------------------

    def _account_api(self):
        if self._account is None:
            from riotwatcher import RiotWatcher  # import paresseux (contrat M1)
            self._account = RiotWatcher(self.settings.api_key)
        return self._account

    def _match_api(self):
        if self._lol is None:
            from riotwatcher import LolWatcher  # import paresseux (contrat M1)
            self._lol = LolWatcher(self.settings.api_key)
        return self._lol

    # -- API publique (contrat ARCHITECTURE.md §M1) ---------------------------

    def resolve_puuid(self) -> str:
        """Riot ID → PUUID via account-v1 by-riot-id (mémoïsé)."""
        if self._puuid is None:
            account = self._account_api().account.by_riot_id(
                self.settings.region,
                self.settings.game_name,
                self.settings.tag_line,
            )
            self._puuid = account["puuid"]
        return self._puuid

    def fetch_match_ids(self, count: int = 50) -> list[str]:
        """Derniers IDs de parties, filtrés sur ``settings.queue_id``
        et sur ``settings.since`` (début du suivi) s'il est configuré."""
        kwargs: dict = {"count": count, "queue": self.settings.queue_id}
        if self.settings.since_epoch_s is not None:
            kwargs["start_time"] = self.settings.since_epoch_s
        ids = self._match_api().match.matchlist_by_puuid(
            self.settings.region,
            self.resolve_puuid(),
            **kwargs,
        )
        return list(ids)

    def fetch_match(self, match_id: str) -> tuple[dict, dict]:
        """(match_dto, timeline_dto) d'une partie."""
        match = self._match_api().match.by_id(self.settings.region, match_id)
        timeline = self._match_api().match.timeline_by_match(self.settings.region, match_id)
        return match, timeline
