"""M4 — Auto-clipping des morts (GDD §5) : fenêtre [T-20 s, T+5 s].

``build_ffmpeg_args`` est PUR (testé) ; ``cut_clip`` fait l'appel ffmpeg
(IO, non testé). Copie de flux (``-c copy``) : découpe quasi instantanée,
précision à la keyframe près — suffisant pour une review.
"""
from __future__ import annotations

from pathlib import Path


def _fmt(x: float) -> str:
    """Format compact pour ffmpeg : 712.5 → "712.5", 25.0 → "25"."""
    return f"{x:g}"


def build_ffmpeg_args(vod_path: Path | str, offset_s: float, death_ts_ms: int,
                      before_s: float = 20, after_s: float = 5, *,
                      out_path: Path | str) -> list[str]:
    """Arguments ffmpeg pour extraire le clip d'une mort (fonction PURE).

    Timestamp VOD de la mort : ``T = offset_s + death_ts_ms / 1000``.
    Fenêtre découpée : ``[T - before_s, T + after_s]`` (début borné à 0).
    ``-ss`` placé AVANT ``-i`` (seek rapide en entrée) ; ``-t`` = durée ;
    ``-c copy`` = pas de ré-encodage.
    """
    t_vod = offset_s + death_ts_ms / 1000.0
    start = max(0.0, t_vod - before_s)
    duration = before_s + after_s
    return [
        "ffmpeg", "-y",
        "-ss", _fmt(start),
        "-i", str(vod_path),
        "-t", _fmt(duration),
        "-c", "copy",
        str(out_path),
    ]


def cut_clip(vod_path: Path | str, offset_s: float, death_ts_ms: int,
             out_path: Path | str, before_s: float = 20,
             after_s: float = 5) -> Path:
    """Découpe le clip via ffmpeg (subprocess — non testé unitairement)."""
    import subprocess

    args = build_ffmpeg_args(vod_path, offset_s, death_ts_ms,
                             before_s, after_s, out_path=out_path)
    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(args, check=True, capture_output=True)
    return Path(out_path)


__all__ = ["build_ffmpeg_args", "cut_clip"]
