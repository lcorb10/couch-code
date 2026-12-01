"""Lanzador de la CLI del hub que funciona desde cualquier carpeta.

``python <repo>/hub/couchcode_cli.py show clip.mp4`` equivale a ``python -m couchcode_hub show clip.mp4``
ejecutado dentro de ``hub``: Python anade la carpeta de este script a ``sys.path``. Asi la skill
``couch-code-show`` puede llamarlo desde la carpeta del proyecto (las rutas relativas se resuelven alli).
"""

import sys

from couchcode_hub.__main__ import main

if __name__ == "__main__":
    sys.exit(main())
