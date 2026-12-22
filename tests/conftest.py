"""Fixtures de teste: banco isolado e pilha ADK mockada."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from google.adk.agents import LlmAgent

from app import domain
from app import db as db_mod
from app.tools import TOOLS_REGULAMENTO, TOOLS_RESERVAS, TOOLS_VISITANTES


@pytest.fixture()
def banco_isolado(tmp_path, monkeypatch):
    """Aponta o banco do domínio para um arquivo temporário e semeia dados."""
    db_path = tmp_path / "condominio.db"
    monkeypatch.setattr(db_mod, "DB_PATH", db_path)
    monkeypatch.setattr(db_mod, "VAR_DIR", tmp_path)
    monkeypatch.setattr(domain, "DB_PATH", db_path)
    db_mod.init_db()
    db_mod.restaurar_dados()
    return db_path


def construir_agentes(mock_por_agente: dict[str, Any]):
    """Monta concierge + 3 especialistas com os modelos mockados."""
    concierge = LlmAgent(
        name="concierge_agent",
        model=mock_por_agente["concierge_agent"],
        instruction="triagem",
        tools=[],
        mode="chat",
    )
    reservas = LlmAgent(
        name="reservas_agent",
        model=mock_por_agente["reservas_agent"],
        instruction="reservas",
        tools=TOOLS_RESERVAS,
        mode="chat",
        disallow_transfer_to_peers=True,
        disallow_transfer_to_parent=False,
        rerun_on_resume=True,
    )
    visitantes = LlmAgent(
        name="visitantes_agent",
        model=mock_por_agente["visitantes_agent"],
        instruction="visitantes",
        tools=TOOLS_VISITANTES,
        mode="chat",
        disallow_transfer_to_peers=True,
        disallow_transfer_to_parent=False,
        rerun_on_resume=True,
    )
    regulamento = LlmAgent(
        name="regulamento_agent",
        model=mock_por_agente["regulamento_agent"],
        instruction="regulamento",
        tools=TOOLS_REGULAMENTO,
        mode="chat",
        disallow_transfer_to_peers=True,
        disallow_transfer_to_parent=False,
        rerun_on_resume=True,
    )
    concierge.sub_agents = [reservas, visitantes, regulamento]
    return concierge


def executar(coro):
    return asyncio.run(coro)
