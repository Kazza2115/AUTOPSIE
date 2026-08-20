"""Configuration d'AUTOPSIE.

Tout ce qui est ajustable vit ici : identité Riot, chemins, et seuils du
moteur de règles (GDD §6). Un fichier ``config.toml`` local surcharge les
défauts ; la clé API vient de l'environnement (``RIOT_API_KEY``).
"""
from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field, fields, replace
from datetime import datetime
from pathlib import Path

DEFAULT_CONFIG_PATH = Path("config.toml")


@dataclass(frozen=True)
class Thresholds:
    """Seuils du moteur de règles v1 (GDD §6).

    Valeurs initiales du GDD, à calibrer sur les 15 premières parties via
    la boucle de validation humaine (table ``corrections``).
    """

    # R1 — Mort isolée sans enjeu
    r1_ally_distance: float = 2500.0      # unités de jeu
    r1_objective_window_s: float = 60.0   # spawn d'objectif dans les 60 s suivantes
    r1_ally_kill_window_s: float = 10.0   # kill allié dans les ±10 s
    # R2 — Facecheck / vision
    r2_ward_distance: float = 1200.0
    r2_ward_window_s: float = 90.0
    # R3 — Position pré-objectif
    r3_spawn_window_s: float = 45.0
    r3_objective_distance: float = 7500.0  # « plus d'une demi-carte »
    # R4 — Dive subi
    r4_tower_distance: float = 900.0
    r4_min_killers: int = 2                # killer + assists
    # R5 — Overstay (confiance plafonnée à moyenne, GDD §6)
    r5_ally_distance: float = 2500.0
    r5_objective_window_s: float = 60.0    # « hors fenêtre d'objectif »
    r5_lane_depth_margin: float = 800.0    # marge au-delà de la T2 ennemie


@dataclass(frozen=True)
class Settings:
    """Réglages globaux de l'outil."""

    game_name: str = "Somalien Affamé"
    tag_line: str = "STP"
    platform: str = "euw1"
    region: str = "europe"
    queue_id: int = 420
    since: str | None = None    # début du suivi ("2026-08-19" ou "19.08.2026")
    db_path: Path = Path("data/autopsie.sqlite3")
    assets_dir: Path = Path("assets")
    out_dir: Path = Path("out")
    vod_dir: Path | None = None
    thresholds: Thresholds = field(default_factory=Thresholds)

    @property
    def riot_id(self) -> str:
        return f"{self.game_name}#{self.tag_line}"

    @property
    def since_epoch_s(self) -> int | None:
        """``since`` en secondes epoch (minuit local), pour l'API Riot."""
        if not self.since:
            return None
        for fmt in ("%Y-%m-%d", "%d.%m.%Y", "%d/%m/%Y"):
            try:
                return int(datetime.strptime(self.since, fmt).timestamp())
            except ValueError:
                continue
        raise ValueError(
            f"date `since` illisible : {self.since!r} "
            "(formats acceptés : 2026-08-19, 19.08.2026, 19/08/2026)"
        )

    @property
    def api_key(self) -> str:
        key = os.environ.get("RIOT_API_KEY", "")
        if not key:
            # Repli une-touche : fichier local (jamais versionné, cf. .gitignore)
            key_file = Path("riot_api_key.txt")
            if key_file.exists():
                key = key_file.read_text(encoding="utf-8").strip()
        if not key:
            raise RuntimeError(
                "Clé Riot introuvable : exporter RIOT_API_KEY, ou écrire la clé "
                "dans un fichier riot_api_key.txt à côté de l'outil."
            )
        return key


def load_settings(path: Path | None = None) -> Settings:
    """Charge ``config.toml`` s'il existe, sinon renvoie les défauts."""
    path = path or DEFAULT_CONFIG_PATH
    if not Path(path).exists():
        return Settings()
    with open(path, "rb") as fh:
        raw = tomllib.load(fh)

    riot = raw.get("riot", {})
    paths = raw.get("paths", {})
    th_raw = raw.get("thresholds", {})

    th_fields = {f.name for f in fields(Thresholds)}
    thresholds = replace(
        Thresholds(), **{k: v for k, v in th_raw.items() if k in th_fields}
    )

    settings = Settings(
        game_name=riot.get("game_name", Settings.game_name),
        tag_line=riot.get("tag_line", Settings.tag_line),
        platform=riot.get("platform", Settings.platform),
        region=riot.get("region", Settings.region),
        queue_id=riot.get("queue_id", Settings.queue_id),
        since=riot.get("since", Settings.since),
        db_path=Path(paths.get("db", Settings.db_path)),
        assets_dir=Path(paths.get("assets", Settings.assets_dir)),
        out_dir=Path(paths.get("out", Settings.out_dir)),
        vod_dir=Path(paths["vod_dir"]) if "vod_dir" in paths else None,
        thresholds=thresholds,
    )
    return settings
