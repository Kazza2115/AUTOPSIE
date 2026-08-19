"""M6 — récupération du fond de carte officiel depuis Data Dragon.

Code réseau volontairement isolé ici : JAMAIS exécuté par les tests
(convention ARCHITECTURE.md — aucune requête réseau dans les tests).
"""
from __future__ import annotations

import json
from pathlib import Path

from .render import MAP_ASSET_NAME

DDRAGON_VERSIONS_URL = "https://ddragon.leagueoflegends.com/api/versions.json"
DDRAGON_MAP_URL = "https://ddragon.leagueoflegends.com/cdn/{version}/img/map/map11.png"


def _resolve_latest_version(timeout: float) -> str:
    """Dernière version Data Dragon (premier élément de versions.json)."""
    from urllib.request import urlopen  # import paresseux : IO réseau

    with urlopen(DDRAGON_VERSIONS_URL, timeout=timeout) as resp:
        versions = json.load(resp)
    if not versions:
        raise RuntimeError("versions.json Data Dragon vide — réessayer plus tard.")
    return versions[0]


def fetch_map_background(assets_dir: Path, version: str = "latest") -> Path:
    """Télécharge ``map11.png`` (Faille de l'invocateur) dans ``assets_dir``.

    Si le fichier existe déjà, il est conservé tel quel (idempotent).
    ``version="latest"`` résout la dernière version via versions.json.
    """
    from urllib.request import urlopen  # import paresseux : IO réseau

    assets_dir = Path(assets_dir)
    target = assets_dir / MAP_ASSET_NAME
    if target.is_file():
        return target

    timeout = 15.0
    if version == "latest":
        version = _resolve_latest_version(timeout)

    assets_dir.mkdir(parents=True, exist_ok=True)
    url = DDRAGON_MAP_URL.format(version=version)
    with urlopen(url, timeout=timeout) as resp:
        data = resp.read()
    target.write_bytes(data)
    return target
