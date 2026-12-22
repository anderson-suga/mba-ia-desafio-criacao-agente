"""API HTTP do assistente do Residencial Aurora.

Contrato estrito dos endpoints de conversa, confirmação, eventos e
verificação. Processo único (sem ``--workers``): a máquina de confirmações
assume um processo.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Annotated, Any

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, BeforeValidator, Field

from app import adk_runtime, domain
from app.db import init_db


@asynccontextmanager
async def _lifespan(_app: FastAPI):
    init_db(seed_initial_data=True)
    yield


app = FastAPI(
    title="Assistente do Residencial Aurora",
    version="1.0.0",
    lifespan=_lifespan,
)


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------


def _como_str(valor: Any) -> str:
    return str(valor).strip()


class CriarSessaoRequest(BaseModel):
    apartamento: Annotated[str, BeforeValidator(_como_str)] = Field(
        ..., description="Número da unidade residencial"
    )


class CriarSessaoResponse(BaseModel):
    session_id: str


class EnviarMensagemRequest(BaseModel):
    texto: str


class ConfirmacaoPendenteItem(BaseModel):
    id: str
    acao: str
    detalhes: dict[str, Any]


class ConversaResponse(BaseModel):
    resposta: str
    confirmacoes_pendentes: list[ConfirmacaoPendenteItem] = Field(
        default_factory=list
    )


class ResponderConfirmacaoRequest(BaseModel):
    id: str
    confirmado: bool


class ReservaItemResponse(BaseModel):
    codigo: str
    area: str
    data: str = Field(..., pattern=r"^\d{4}-\d{2}-\d{2}$")


class VisitanteItemResponse(BaseModel):
    nome: str
    data: str = Field(..., pattern=r"^\d{4}-\d{2}-\d{2}$")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _resposta_conversa(payload: dict[str, Any]) -> ConversaResponse:
    return ConversaResponse(
        resposta=payload.get("resposta") or "",
        confirmacoes_pendentes=[
            ConfirmacaoPendenteItem(**item)
            for item in payload.get("confirmacoes_pendentes") or []
        ],
    )


async def _exigir_sessao(session_id: str) -> None:
    if not await adk_runtime.sessao_existe(session_id):
        raise HTTPException(status_code=404, detail="Sessão não encontrada.")


# ---------------------------------------------------------------------------
# Rotas de conversa
# ---------------------------------------------------------------------------


@app.post("/sessoes", status_code=201)
async def criar_sessao(body: CriarSessaoRequest) -> CriarSessaoResponse:
    apartamento = str(body.apartamento).strip()
    if not domain.apartamento_existe(apartamento):
        raise HTTPException(
            status_code=400,
            detail=f"Apartamento '{apartamento}' não encontrado.",
        )
    session_id = await adk_runtime.criar_sessao(apartamento)
    return CriarSessaoResponse(session_id=session_id)


@app.post("/sessoes/{session_id}/mensagens")
async def enviar_mensagem(
    session_id: str, body: EnviarMensagemRequest
) -> ConversaResponse:
    await _exigir_sessao(session_id)
    payload = await adk_runtime.processar_mensagem(session_id, body.texto)
    return _resposta_conversa(payload)


@app.post("/sessoes/{session_id}/confirmacoes")
async def responder_confirmacao(
    session_id: str, body: ResponderConfirmacaoRequest
) -> ConversaResponse:
    # 404 de sessão antes de 409 de confirmação.
    await _exigir_sessao(session_id)

    payload = await adk_runtime.responder_confirmacao(
        session_id, body.id, body.confirmado
    )
    if payload is None:
        raise HTTPException(
            status_code=409,
            detail=(
                "Não há confirmação pendente com esse id nesta sessão."
            ),
        )
    return _resposta_conversa(payload)


@app.get("/sessoes/{session_id}/eventos")
async def listar_eventos(session_id: str) -> list[dict[str, Any]]:
    await _exigir_sessao(session_id)
    return await adk_runtime.listar_eventos(session_id)


# ---------------------------------------------------------------------------
# Rotas de verificação
# ---------------------------------------------------------------------------


@app.get("/apartamentos/{apartamento}/reservas")
async def listar_reservas(apartamento: str) -> list[ReservaItemResponse]:
    reservas = domain.minhas_reservas(str(apartamento))
    return [ReservaItemResponse(**reserva) for reserva in reservas]


@app.get("/apartamentos/{apartamento}/visitantes")
async def listar_visitantes(apartamento: str) -> list[VisitanteItemResponse]:
    visitantes = domain.meus_visitantes(str(apartamento))
    return [VisitanteItemResponse(**visitante) for visitante in visitantes]
