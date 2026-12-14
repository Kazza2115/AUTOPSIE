"""Tests de M4 (autopsie/clip) — uniquement la fonction PURE build_ffmpeg_args.

Convention (ARCHITECTURE.md §Stubs + GDD §5) : timestamp VOD de la mort
``T = offset_s + death_ts_ms / 1000`` ; fenêtre ``[T - 20 s, T + 5 s]`` par
défaut, début borné à 0.
"""
from __future__ import annotations

from autopsie.clip import build_ffmpeg_args


def test_nominal():
    # offset 132.5, mort à 600000 ms → T = 732.5 ; début = T - 20 = 712.5
    args = build_ffmpeg_args("vod.mp4", 132.5, 600000, out_path="d1.mp4")
    assert args[0] == "ffmpeg"
    assert args[args.index("-ss") + 1] == "712.5"
    assert args[args.index("-t") + 1] == "25"        # 20 + 5
    assert args[args.index("-c") + 1] == "copy"


def test_ss_avant_i():
    args = build_ffmpeg_args("vod.mp4", 132.5, 600000, out_path="d1.mp4")
    assert args.index("-ss") < args.index("-i")      # seek d'entrée (rapide)


def test_borne_a_zero():
    # mort à 5 s, offset -10 → T = -5 ; T - 20 = -25 → borné à 0
    args = build_ffmpeg_args("vod.mp4", -10.0, 5000, out_path="d1.mp4")
    assert args[args.index("-ss") + 1] == "0"
    assert args[args.index("-t") + 1] == "25"


def test_noms_de_fichiers():
    args = build_ffmpeg_args("game7.mkv", 132.5, 600000, out_path="out/d3.mp4")
    assert args[args.index("-i") + 1] == "game7.mkv"
    assert args[-1] == "out/d3.mp4"                  # sortie en dernier


def test_fenetre_personnalisee():
    # before 10 / after 2 → début T - 10 = 722.5, durée 12
    args = build_ffmpeg_args("vod.mp4", 132.5, 600000,
                             before_s=10, after_s=2, out_path="d1.mp4")
    assert args[args.index("-ss") + 1] == "722.5"
    assert args[args.index("-t") + 1] == "12"
