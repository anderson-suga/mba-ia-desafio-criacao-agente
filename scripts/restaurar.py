"""Restaura reservas e visitantes ao estado inicial de ``dados/*.json``.

Uso::

    uv run python scripts/restaurar.py

Preserva as sessões do ADK, a tabela ``sessoes`` e ``codigos_historico``.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from app.db import restaurar_dados  # noqa: E402


def main() -> int:
    restaurar_dados()
    print("Dados restaurados a partir de dados/*.json.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
