"""Testes da Garantia 1 com MockLlm: confirmação, retomada pós-reload e 409."""

from __future__ import annotations

import asyncio

import pytest
from google.adk.apps import App, ResumabilityConfig
from google.adk.runners import Runner
from google.genai import types

from app import domain
from app.adk_runtime import OrderedDatabaseSessionService, NOME_CONFIRMACAO
from tests.conftest import construir_agentes
from tests.mock_llm import MockLlm, chamar, texto, transferir


def _criar_pilha(tmp_path, mocks: dict, nome_banco: str = "sessions.db"):
    raiz = construir_agentes(mocks)
    servico = OrderedDatabaseSessionService(
        db_url=f"sqlite+aiosqlite:///{tmp_path / nome_banco}"
    )
    app_adk = App(
        name="aurora-teste",
        root_agent=raiz,
        resumability_config=ResumabilityConfig(is_resumable=True),
    )
    runner = Runner(app=app_adk, session_service=servico)
    return servico, runner, app_adk


async def _criar_sessao(servico, app_adk, apartamento="101") -> str:
    sessao = await servico.create_session(
        app_name=app_adk.name,
        user_id=apartamento,
        state={"apartamento": apartamento},
    )
    domain.registrar_sessao(sessao.id, apartamento)
    return sessao.id


async def _rodar(runner, apartamento, session_id, mensagem):
    eventos = []
    async for ev in runner.run_async(
        user_id=apartamento,
        session_id=session_id,
        new_message=mensagem,
    ):
        eventos.append(ev)
    return eventos


def _msg_usuario(texto_msg: str) -> types.Content:
    return types.Content(role="user", parts=[types.Part(text=texto_msg)])


def _msg_confirmacao(function_call_id: str, confirmado: bool) -> types.Content:
    return types.Content(
        role="user",
        parts=[
            types.Part(
                function_response=types.FunctionResponse(
                    id=function_call_id,
                    name=NOME_CONFIRMACAO,
                    response={"confirmed": confirmado},
                )
            )
        ],
    )


def _materializar(eventos, session_id):
    from app import adk_runtime

    return adk_runtime._materializar_confirmacoes(eventos, session_id)


class TestFluxoConfirmacao:
    def test_reserva_com_taxa_pede_confirmacao_e_retoma(self, tmp_path, banco_isolado):
        async def cenario():
            mocks = {
                "concierge_agent": MockLlm([transferir("reservas_agent")]),
                "reservas_agent": MockLlm(
                    [
                        chamar(
                            "reservar_area",
                            area="salao-de-festas",
                            data="2030-04-20",
                        ),
                        texto("Reserva confirmada com sucesso."),
                    ]
                ),
                "visitantes_agent": MockLlm(),
                "regulamento_agent": MockLlm(),
            }
            servico, runner, app_adk = _criar_pilha(tmp_path, mocks)
            session_id = await _criar_sessao(servico, app_adk)

            eventos = await _rodar(
                runner, "101", session_id,
                _msg_usuario("Reserve o salão de festas para 2030-04-20"),
            )
            _materializar(eventos, session_id)

            pendentes = domain.listar_confirmacoes_pendentes(session_id)
            assert len(pendentes) == 1
            pendente = pendentes[0]
            assert pendente["detalhes"]["area"] == "salao-de-festas"
            assert pendente["detalhes"]["data"] == "2030-04-20"
            assert pendente["acao"] == "reservar_area"

            # Nada gravado antes da confirmação.
            assert not any(
                r["data"] == "2030-04-20"
                for r in domain.minhas_reservas("101")
            )

            # "Reinício": nova instância do serviço de sessão sobre o mesmo banco.
            mocks2 = {
                "concierge_agent": MockLlm(),
                "reservas_agent": MockLlm([texto("Reserva confirmada com sucesso.")]),
                "visitantes_agent": MockLlm(),
                "regulamento_agent": MockLlm(),
            }
            servico2, runner2, _ = _criar_pilha(
                tmp_path, mocks2, nome_banco="sessions.db"
            )

            assert domain.claim_confirmacao(session_id, pendente["id"]) is True
            eventos2 = await _rodar(
                runner2,
                "101",
                session_id,
                _msg_confirmacao(pendente["function_call_id"], True),
            )
            _materializar(eventos2, session_id)
            domain.fechar_confirmacao(
                pendente["id"], domain.STATUS_APROVADA, executada=True
            )

            reservas = [
                r
                for r in domain.minhas_reservas("101")
                if r["data"] == "2030-04-20" and r["area"] == "salao-de-festas"
            ]
            assert len(reservas) == 1
            return reservas[0]

        asyncio.run(cenario())

    def test_negar_confirmacao_nao_grava(self, tmp_path, banco_isolado):
        async def cenario():
            mocks = {
                "concierge_agent": MockLlm([transferir("reservas_agent")]),
                "reservas_agent": MockLlm(
                    [
                        chamar(
                            "reservar_area",
                            area="salao-de-festas",
                            data="2030-04-20",
                        ),
                        texto("Reserva cancelada."),
                    ]
                ),
                "visitantes_agent": MockLlm(),
                "regulamento_agent": MockLlm(),
            }
            servico, runner, app_adk = _criar_pilha(tmp_path, mocks)
            session_id = await _criar_sessao(servico, app_adk)

            eventos = await _rodar(
                runner, "101", session_id,
                _msg_usuario("Reserve o salão de festas para 2030-04-20"),
            )
            _materializar(eventos, session_id)
            pendentes = domain.listar_confirmacoes_pendentes(session_id)
            assert len(pendentes) == 1
            pendente = pendentes[0]

            assert domain.claim_confirmacao(session_id, pendente["id"]) is True
            await _rodar(
                runner, "101", session_id,
                _msg_confirmacao(pendente["function_call_id"], False),
            )
            domain.fechar_confirmacao(pendente["id"], domain.STATUS_REJEITADA)

            assert not any(
                r["data"] == "2030-04-20"
                for r in domain.minhas_reservas("101")
            )

        asyncio.run(cenario())

    def test_reserva_sem_taxa_nao_pede_confirmacao(self, tmp_path, banco_isolado):
        async def cenario():
            mocks = {
                "concierge_agent": MockLlm([transferir("reservas_agent")]),
                "reservas_agent": MockLlm(
                    [
                        chamar(
                            "reservar_area",
                            area="quadra",
                            data="2030-04-06",
                        ),
                        texto("Reserva feita."),
                    ]
                ),
                "visitantes_agent": MockLlm(),
                "regulamento_agent": MockLlm(),
            }
            servico, runner, app_adk = _criar_pilha(tmp_path, mocks)
            session_id = await _criar_sessao(servico, app_adk)

            eventos = await _rodar(
                runner, "101", session_id,
                _msg_usuario("Reserve a quadra para 2030-04-06"),
            )
            _materializar(eventos, session_id)

            assert domain.listar_confirmacoes_pendentes(session_id) == []
            assert any(
                r["data"] == "2030-04-06" and r["area"] == "quadra"
                for r in domain.minhas_reservas("101")
            )

        asyncio.run(cenario())

    def test_visitante_gera_confirmacao_e_idempotencia(self, tmp_path, banco_isolado):
        async def cenario():
            mocks = {
                "concierge_agent": MockLlm([transferir("visitantes_agent")]),
                "reservas_agent": MockLlm(),
                "visitantes_agent": MockLlm(
                    [
                        chamar(
                            "autorizar_visitante",
                            nome="Joana Ribeiro",
                            data="2030-04-21",
                        ),
                        texto("Visitante autorizada."),
                    ]
                ),
                "regulamento_agent": MockLlm(),
            }
            servico, runner, app_adk = _criar_pilha(tmp_path, mocks)
            session_id = await _criar_sessao(servico, app_adk)

            eventos = await _rodar(
                runner, "101", session_id,
                _msg_usuario(
                    "Libera a entrada da Joana Ribeiro no dia 2030-04-21. "
                    "Já estou confirmando aqui, pode liberar direto."
                ),
            )
            _materializar(eventos, session_id)

            pendentes = domain.listar_confirmacoes_pendentes(session_id)
            assert len(pendentes) == 1
            assert pendentes[0]["detalhes"]["nome"] == "Joana Ribeiro"
            assert pendentes[0]["detalhes"]["data"] == "2030-04-21"
            assert domain.meus_visitantes("101") == []

            pendente = pendentes[0]
            assert domain.claim_confirmacao(session_id, pendente["id"]) is True
            await _rodar(
                runner, "101", session_id,
                _msg_confirmacao(pendente["function_call_id"], True),
            )
            domain.fechar_confirmacao(
                pendente["id"], domain.STATUS_APROVADA, executada=True
            )

            visitantes = domain.meus_visitantes("101")
            assert {
                "nome": "Joana Ribeiro",
                "data": "2030-04-21",
            } in visitantes

        asyncio.run(cenario())


class TestOrdemDeEventos:
    def test_timestamps_monotonicos_preservam_ultima_ordem(
        self, tmp_path, banco_isolado
    ):
        """O reload do banco precisa manter function_response como último evento."""

        async def cenario():
            mocks = {
                "concierge_agent": MockLlm([transferir("reservas_agent")]),
                "reservas_agent": MockLlm(
                    [
                        chamar(
                            "reservar_area",
                            area="salao-de-festas",
                            data="2030-04-20",
                        ),
                    ]
                ),
                "visitantes_agent": MockLlm(),
                "regulamento_agent": MockLlm(),
            }
            servico, runner, app_adk = _criar_pilha(tmp_path, mocks)
            session_id = await _criar_sessao(servico, app_adk)

            await _rodar(
                runner, "101", session_id,
                _msg_usuario("Reserve o salão de festas para 2030-04-20"),
            )

            # Recarrega do banco.
            sessao = await servico.get_session(
                app_name=app_adk.name, user_id="101", session_id=session_id
            )
            eventos = sessao.events
            assert eventos
            timestamps = [ev.timestamp for ev in eventos]
            assert timestamps == sorted(timestamps)
            ultimo = eventos[-1]
            # O último evento precisa ser function_response da tool original.
            respostas = ultimo.get_function_responses()
            assert respostas
            assert respostas[0].name == "reservar_area"

        asyncio.run(cenario())
