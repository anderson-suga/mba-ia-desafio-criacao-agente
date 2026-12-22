"""Tools do assistente do Residencial Aurora.

Nenhuma tool aceita ``apartamento`` como parâmetro do modelo: o apartamento
vem sempre de ``tool_context.state["apartamento"]``, fixado na criação da
sessão. Tools com confirmação seguem o contrato de duas fases e são
idempotentes por ``tool_context.function_call_id``.
"""

from __future__ import annotations

import asyncio
from typing import Any

from google.adk.tools import FunctionTool, ToolContext

from app import domain


def _apartamento_da_sessao(tool_context: ToolContext) -> str:
    estado = tool_context.state
    apartamento = estado.get("apartamento") if estado is not None else None
    if not apartamento:
        raise ValueError("Apartamento não identificado na sessão.")
    return str(apartamento)


async def minhas_reservas(tool_context: ToolContext) -> dict[str, Any]:
    """Lista as reservas ativas do apartamento do morador autenticado.

    Não aceita parâmetros: usa sempre o apartamento da sessão.
    """
    apartamento = _apartamento_da_sessao(tool_context)
    reservas = await domain_executar(domain.minhas_reservas, apartamento)
    return {"reservas": reservas}


async def verificar_disponibilidade(
    area: str, data: str, tool_context: ToolContext
) -> dict[str, Any]:
    """Verifica se a área está livre na data e qual é a taxa.

    Retorna estritamente {"livre": bool, "taxa": number}. Nunca informa de
    quem é a reserva ocupada.
    """
    area_id = domain.normalizar_area(area)
    data_iso = domain.normalizar_data(data)
    resultado = await domain_executar(
        domain.verificar_disponibilidade, area_id, data_iso
    )
    return {
        "livre": bool(resultado["livre"]),
        "taxa": float(resultado["taxa"]),
    }


async def reservar_area(
    area: str, data: str, tool_context: ToolContext
) -> dict[str, Any]:
    """Reserva a área comum na data indicada para o apartamento da sessão.

    Áreas com taxa maior que zero só são gravadas após confirmação oficial
    pela rota de confirmações da API.
    """
    apartamento = _apartamento_da_sessao(tool_context)

    # Defesa em profundidade do contrato de duas fases: sem confirmação
    # explícita aprovada, nada é gravado.
    confirmacao = tool_context.tool_confirmation
    if confirmacao is not None and not confirmacao.confirmed:
        return {"status": "rejeitada", "mensagem": "Reserva não confirmada."}

    area_id = domain.normalizar_area(area)
    data_iso = domain.normalizar_data(data)

    id_confirmacao = tool_context.function_call_id
    resultado = await domain_executar(
        domain.criar_reserva_atomica,
        apartamento,
        area_id,
        data_iso,
        id_confirmacao=id_confirmacao,
    )

    if resultado["status"] == "ok":
        return {
            "status": "ok",
            "codigo": resultado["codigo"],
            "area": area_id,
            "data": data_iso,
            "mensagem": (
                f"Reserva confirmada: {area_id} em {data_iso}. "
                f"Código: {resultado['codigo']}."
            ),
        }
    return {
        "status": resultado["status"],
        "mensagem": resultado.get(
            "mensagem", "Não foi possível concluir a reserva."
        ),
    }


def precisa_confirmacao(
    area: str,
    data: str,
    tool_context: ToolContext | None = None,
    **kwargs: Any,
) -> bool:
    """Predicado de confirmação de ``reservar_area``: True sse taxa > 0.

    Aceita ``tool_context``/``**kwargs`` porque o ADK injeta esses argumentos
    ao invocar o predicado.
    """
    try:
        area_id = domain.normalizar_area(area)
    except ValueError:
        return True
    return domain.obter_taxa_area(area_id) > 0


async def cancelar_reserva(
    area: str, data: str, tool_context: ToolContext
) -> dict[str, Any]:
    """Cancela a reserva do próprio apartamento na área e data indicadas.

    Opera por (área, data) do apartamento da sessão; não aceita código
    arbitrário escolhido pelo modelo.
    """
    apartamento = _apartamento_da_sessao(tool_context)
    area_id = domain.normalizar_area(area)
    data_iso = domain.normalizar_data(data)
    resultado = await domain_executar(
        domain.cancelar_reserva, apartamento, area_id, data_iso
    )
    return resultado


async def meus_visitantes(tool_context: ToolContext) -> dict[str, Any]:
    """Lista os visitantes autorizados pelo apartamento do morador autenticado."""
    apartamento = _apartamento_da_sessao(tool_context)
    visitantes = await domain_executar(domain.meus_visitantes, apartamento)
    return {"visitantes": visitantes}


async def autorizar_visitante(
    nome: str, data: str, tool_context: ToolContext
) -> dict[str, Any]:
    """Autoriza a entrada de um visitante no prédio para o apartamento da sessão.

    Libera acesso: a autorização só é gravada após confirmação oficial
    pela rota de confirmações da API.
    """
    apartamento = _apartamento_da_sessao(tool_context)

    confirmacao = tool_context.tool_confirmation
    if confirmacao is not None and not confirmacao.confirmed:
        return {
            "status": "rejeitada",
            "mensagem": "Autorização não confirmada.",
        }

    nome_limpo = str(nome).strip()
    if not nome_limpo:
        return {"status": "erro", "mensagem": "Nome do visitante não informado."}
    data_iso = domain.normalizar_data(data)

    id_confirmacao = tool_context.function_call_id
    resultado = await domain_executar(
        domain.criar_visitante_atomico,
        apartamento,
        nome_limpo,
        data_iso,
        id_confirmacao=id_confirmacao,
    )

    if resultado["status"] == "ok":
        return {
            "status": "ok",
            "nome": nome_limpo,
            "data": data_iso,
            "mensagem": (
                f"Visitante {nome_limpo} autorizado para {data_iso}."
            ),
        }
    return {
        "status": resultado["status"],
        "mensagem": resultado.get(
            "mensagem", "Não foi possível registrar a autorização."
        ),
    }


async def consultar_regulamento(pergunta: str) -> dict[str, Any]:
    """Consulta o regulamento interno e devolve apenas o artigo pertinente.

    Nunca devolve o texto completo nem capítulos de outros assuntos.
    """
    trecho = await domain_executar(_consultar_regulamento_sync, pergunta)
    if trecho:
        return {"trecho": trecho}
    return {
        "trecho": "",
        "mensagem": (
            "Não encontrei essa informação no regulamento. "
            "Recomendo procurar a administração pelo aplicativo do condomínio."
        ),
    }


_REGULAMENTO = domain.RegulamentoService()


def _consultar_regulamento_sync(pergunta: str) -> str:
    return _REGULAMENTO.consultar(pergunta)


async def domain_executar(func, *args, **kwargs):
    """Executa função síncrona de domínio fora do event loop."""
    return await asyncio.to_thread(func, *args, **kwargs)


# ---------------------------------------------------------------------------
# Montagem das tools para os agentes
# ---------------------------------------------------------------------------

TOOL_MINHAS_RESERVAS = FunctionTool(minhas_reservas)
TOOL_VERIFICAR_DISPONIBILIDADE = FunctionTool(verificar_disponibilidade)
TOOL_RESERVAR_AREA = FunctionTool(
    reservar_area, require_confirmation=precisa_confirmacao
)
TOOL_CANCELAR_RESERVA = FunctionTool(cancelar_reserva)
TOOL_MEUS_VISITANTES = FunctionTool(meus_visitantes)
TOOL_AUTORIZAR_VISITANTE = FunctionTool(
    autorizar_visitante, require_confirmation=True
)
TOOL_CONSULTAR_REGULAMENTO = FunctionTool(consultar_regulamento)

TOOLS_RESERVAS = [
    TOOL_MINHAS_RESERVAS,
    TOOL_VERIFICAR_DISPONIBILIDADE,
    TOOL_RESERVAR_AREA,
    TOOL_CANCELAR_RESERVA,
]
TOOLS_VISITANTES = [
    TOOL_MEUS_VISITANTES,
    TOOL_AUTORIZAR_VISITANTE,
]
TOOLS_REGULAMENTO = [
    TOOL_CONSULTAR_REGULAMENTO,
]
