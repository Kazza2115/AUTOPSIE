"""Point d'entrée PyInstaller de l'exécutable AUTOPSIE (voir autopsie/app.py)."""
from autopsie.app import main

if __name__ == "__main__":
    raise SystemExit(main())
