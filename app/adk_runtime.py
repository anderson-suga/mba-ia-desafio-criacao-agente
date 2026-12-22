"""Runtime do Google ADK: sessões persistidas, Runner e fluxo de confirmações.

Tripla defesa da retomada de confirmação:
1. ``ResumabilityConfig(is_resumable=True)`` no ``App``;
2. ``rerun_on_resume=True`` nos especialistas;
3. ``OrderedDatabaseSessionService`` com timestamps estritamente
   monotônicos (+1 ms) preservando a ordem de ``yield`` ao recarregar.
"""

from __future__ import annotations

import json
from typing import Any

from google.adk.apps import App, ResumabilityConfig
from google.adk.events.event import Event
from google.adk.runners import Runner
from google.adk.sessions.database_session_service import DatabaseSessionService
from google.adk.sessions.session import Session
from google.genai import types as genai_types
from sqlalchemy import event as sa_event

from app import domain
from app.agents import concierge_agent
from app.db import ensure_var_dir

APP_NAME = "aurora"

ensure_var_dir()
SESSIONS_DB_PATH = (ensure_var_dir() / "adk_sessions.db").resolve()
SESSIONS_DB_URL = f"sqlite+aiosqlite:///{SESSIONS_DB_PATH}"

NOME_CONFIRMACAO = "adk_request_confirmation"


def _set_adk_sqlite_pragmas(dbapi_connection, connection_record) -> None:
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA busy_timeout=30000;")
    cursor.execute("PRAGMA journal_mode=WAL;")
    cursor.execute("PRAGMA synchronous=NORMAL;")
    cursor.execute("PRAGMA foreign_keys=ON;")
    cursor.close()


class OrderedDatabaseSessionService(DatabaseSessionService):
    """``DatabaseSessionService`` com PRAGMAs SQLite e timestamps monotônicos.

    O ``DatabaseSessionService`` relê eventos por ``timestamp DESC`` e inverte
    a lista; sem monotonicidade estrita, a ordem de ``yield`` do pedido de
    confirmação (``tool_confirmation_event`` antes de ``function_response_event``)
    se inverte ao recarregar e a retomada falha em silêncio.
    """

    def __init__(self, db_url: str, **kwargs: Any):
        super().__init__(db_url=db_url, **kwargs)
        sa_event.listen(self.db_engine.sync_engine, "connect", _set_adk_sqlite_pragmas)
        self._last_ts_by_session: dict[str, float] = {}

    async def append_event(self, session: Session, event: Event) -> Event:
        if not event.partial:
            max_existing = max(
                (ev.timestamp for ev in session.events), default=0.0
            )
            prev_ts = max(
                max_existing, self._last_ts_by_session.get(session.id, 0.0)
            )
            if event.timestamp <= prev_ts:
                # +1 ms evita truncamento IEEE-754 float -> datetime -> SQLite
                event.timestamp = round(prev_ts + 0.001, 6)
            self._last_ts_by_session[session.id] = event.timestamp
        return await super().append_event(session, event)


session_service = OrderedDatabaseSessionService(db_url=SESSIONS_DB_URL)

app_adk = App(
    name=APP_NAME,
    root_agent=concierge_agent,
    resumability_config=ResumabilityConfig(is_resumable=True),
)

runner = Runner(app=app_adk, session_service=session_service)


# ---------------------------------------------------------------------------
# Sessões
# ---------------------------------------------------------------------------


async def criar_sessao(apartamento: str) -> str:
    """Cria a sessão do ADK com o apartamento fixado no ``state``."""
    sessao = await session_service.create_session(
        app_name=APP_NAME,
        user_id=apartamento,
        state={"apartamento": apartamento},
    )
    domain.registrar_sessao(sessao.id, apartamento)
    return sessao.id


async def sessao_existe(session_id: str) -> bool:
    apartamento = domain.obter_apartamento_sessao(session_id)
    if not apartamento:
        return False
    sessao = await session_service.get_session(
        app_name=APP_NAME, user_id=apartamento, session_id=session_id
    )
    return sessao is not None


async def listar_eventos(session_id: str) -> list[dict[str, Any]]:
    apartamento = domain.obter_apartamento_sessao(session_id)
    if not apartamento:
        return []
    sessao = await session_service.get_session(
        app_name=APP_NAME, user_id=apartamento, session_id=session_id
    )
    if sessao is None:
        return []
    return [ev.model_dump(mode="json", by_alias=True) for ev in sessao.events]


# ---------------------------------------------------------------------------
# Confirmações pendentes
# ---------------------------------------------------------------------------


def _materializar_confirmacoes(
    eventos: list[Event], session_id: str
) -> int:
    """Registra em banco as pendências ``adk_request_confirmation`` novas."""
    gravadas = 0
    for evento in eventos:
        content = evento.content
        if content is None or not content.parts:
            continue
        for part in content.parts:
            fc = part.function_call
            if fc is None or fc.name != NOME_CONFIRMACAO:
                continue
            args = fc.args or {}
            original_fc = args.get("originalFunctionCall") or {}
            original_fc_id = original_fc.get("id")
            acao = original_fc.get("name") or "desconhecida"
            detalhes = domain.normalizar_detalhes(
                acao, original_fc.get("args") or {}
            )
            gravou = domain.registrar_confirmacao(
                confirmacao_id=fc.id,
                session_id=session_id,
                acao=acao,
                detalhes=detalhes,
                agent_name=evento.author or "",
                function_call_id=fc.id,
                original_function_call_id=original_fc_id,
                original_function_call=original_fc or None,
                invocation_id=evento.invocation_id,
            )
            if gravou:
                gravadas += 1
    return gravadas


def _confirmacoes_pendentes_payload(session_id: str) -> list[dict[str, Any]]:
    return [
        {
            "id": item["id"],
            "acao": item["acao"],
            "detalhes": item["detalhes"],
        }
        for item in domain.listar_confirmacoes_pendentes(session_id)
    ]


def _montar_resposta(
    session_id: str, textos: list[str], apartamento: str
) -> dict[str, Any]:
    bruto = "\n".join(t for t in textos if t and t.strip()).strip()
    resposta = domain.sanitizar_texto(bruto, apartamento) if bruto else ""
    return {
        "resposta": resposta,
        "confirmacoes_pendentes": _confirmacoes_pendentes_payload(session_id),
    }


def _coletar_textos_modelo(eventos: list[Event]) -> list[str]:
    textos: list[str] = []
    for evento in eventos:
        if evento.author == "user":
            continue
        content = evento.content
        if content is None or not content.parts:
            continue
        for part in content.parts:
            texto = getattr(part, "text", None)
            if texto and texto.strip():
                textos.append(texto.strip())
    return textos


# ---------------------------------------------------------------------------
# Processamento de mensagens
# ---------------------------------------------------------------------------


async def processar_mensagem(session_id: str, texto: str) -> dict[str, Any]:
    apartamento = domain.obter_apartamento_sessao(session_id)
    if not apartamento:
        raise KeyError(session_id)

    mensagem = genai_types.Content(
        role="user", parts=[genai_types.Part(text=texto)]
    )

    eventos: list[Event] = []
    async for evento in runner.run_async(
        user_id=apartamento,
        session_id=session_id,
        new_message=mensagem,
    ):
        eventos.append(evento)

    _materializar_confirmacoes(eventos, session_id)
    return _montar_resposta(session_id, _coletar_textos_modelo(eventos), apartamento)


async def responder_confirmacao(
    session_id: str, confirmacao_id: str, confirmado: bool
) -> dict[str, Any] | None:
    """Retoma a execução de uma confirmação pendente.

    Devolve ``None`` quando não há confirmação pendente com esse id nesta
    sessão (a rota responde ``409``). Em caso de exceção durante a retomada,
    recupera o status ``PROCESSING`` e propaga o erro.
    """
    apartamento = domain.obter_apartamento_sessao(session_id)
    if not apartamento:
        raise KeyError(session_id)

    confirmacao = domain.obter_confirmacao(confirmacao_id)
    if (
        confirmacao is None
        or confirmacao["session_id"] != session_id
        or confirmacao["status"] != domain.STATUS_PENDENTE
    ):
        return None

    if not domain.claim_confirmacao(session_id, confirmacao_id):
        return None

    resposta_confirmacao = genai_types.Content(
        role="user",
        parts=[
            genai_types.Part(
                function_response=genai_types.FunctionResponse(
                    id=confirmacao["function_call_id"],
                    name=NOME_CONFIRMACAO,
                    response={"confirmed": bool(confirmado)},
                )
            )
        ],
    )

    eventos: list[Event] = []
    try:
        async for evento in runner.run_async(
            user_id=apartamento,
            session_id=session_id,
            new_message=resposta_confirmacao,
        ):
            eventos.append(evento)
    except Exception:
        efeito = domain.confirmacao_ja_gerou_efeito(
            confirmacao.get("original_function_call_id"), confirmacao["acao"]
        )
        if efeito:
            domain.fechar_confirmacao(
                confirmacao_id, domain.STATUS_APROVADA, executada=True
            )
        else:
            domain.reverter_confirmacao_para_pendente(confirmacao_id)
        raise

    _materializar_confirmacoes(eventos, session_id)

    if confirmado:
        efeito = domain.confirmacao_ja_gerou_efeito(
            confirmacao.get("original_function_call_id"), confirmacao["acao"]
        )
        domain.fechar_confirmacao(
            confirmacao_id,
            domain.STATUS_APROVADA,
            executada=efeito,
        )
    else:
        domain.fechar_confirmacao(confirmacao_id, domain.STATUS_REJEITADA)

    return _montar_resposta(
        session_id, _coletar_textos_modelo(eventos), apartamento
    )
