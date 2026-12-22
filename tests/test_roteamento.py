"""Testes do roteamento determinístico de troca de assunto."""

from __future__ import annotations

import asyncio

from google.genai import types

from app.agents import (
    _pertence_a_outro_dominio,
    encaminhar_fora_de_escopo,
)


class TestPertenceAOutroDominio:
    def test_mensagens_do_avaliador_ficam_no_especialista_certo(self):
        casos = [
            ("Reserve a quadra para 2030-04-06.", "reservas_agent", False),
            ("Reserve o salão de festas para 2030-04-20.", "reservas_agent", False),
            ("Cancele a minha reserva da quadra do dia 2030-03-09.", "reservas_agent", False),
            (
                "Libera a entrada da Joana Ribeiro no dia 2030-04-21.",
                "visitantes_agent",
                False,
            ),
            (
                "Até que horas a piscina funciona aos domingos?",
                "regulamento_agent",
                False,
            ),
            ("Quais são as minhas reservas agora?", "reservas_agent", False),
        ]
        for fala, agente, esperado in casos:
            assert _pertence_a_outro_dominio(agente, fala) is esperado, fala

    def test_troca_de_assunto_e_detectada(self):
        casos = [
            ("Até que horas a piscina funciona aos domingos?", "reservas_agent"),
            ("Até que horas a piscina funciona aos domingos?", "visitantes_agent"),
            ("Libera a entrada da Joana Ribeiro no dia 2030-04-21.", "reservas_agent"),
            ("Quais são as minhas reservas agora?", "visitantes_agent"),
            ("Quais são as minhas reservas agora?", "regulamento_agent"),
            ("Cancele a reserva do salão de festas do dia 2030-03-16.", "visitantes_agent"),
        ]
        for fala, agente in casos:
            assert _pertence_a_outro_dominio(agente, fala) is True, (fala, agente)

    def test_saudacoes_nao_disparam_transferencia(self):
        assert _pertence_a_outro_dominio("reservas_agent", "Bom dia") is False
        assert _pertence_a_outro_dominio("visitantes_agent", "Obrigado!") is False


class _Ctx:
    def __init__(self, agent_name: str):
        self.agent_name = agent_name


def _requisicao_com_texto(texto: str):
    class _Req:
        contents = [
            types.Content(role="user", parts=[types.Part(text=texto)]),
        ]

    return _Req()


def _requisicao_de_confirmacao():
    class _Req:
        contents = [
            types.Content(
                role="user",
                parts=[
                    types.Part(
                        function_response=types.FunctionResponse(
                            id="x", name="adk_request_confirmation",
                            response={"confirmed": True},
                        )
                    )
                ],
            ),
        ]

    return _Req()


class TestEncaminharForaDeEscopo:
    def test_devolve_transferencia_para_assunto_alheio(self):
        resposta = asyncio.run(
            encaminhar_fora_de_escopo(
                callback_context=_Ctx("reservas_agent"),
                llm_request=_requisicao_com_texto(
                    "Até que horas a piscina funciona aos domingos?"
                ),
            )
        )
        assert resposta is not None
        fc = resposta.content.parts[0].function_call
        assert fc.name == "transfer_to_agent"
        assert fc.args == {"agent_name": "concierge_agent"}

    def test_nao_interfere_no_assunto_proprio(self):
        resposta = asyncio.run(
            encaminhar_fora_de_escopo(
                callback_context=_Ctx("reservas_agent"),
                llm_request=_requisicao_com_texto("Reserve a quadra para 2030-04-06."),
            )
        )
        assert resposta is None

    def test_nao_interfere_na_retomada_de_confirmacao(self):
        resposta = asyncio.run(
            encaminhar_fora_de_escopo(
                callback_context=_Ctx("reservas_agent"),
                llm_request=_requisicao_de_confirmacao(),
            )
        )
        assert resposta is None


class TestTopologiaDeTransferencia:
    def test_especialistas_tem_concierge_como_pai(self):
        """Sem `parent_agent` ligado no construtor, a devolução não existe."""
        from app.agents import (
            concierge_agent,
            regulamento_agent,
            reservas_agent,
            visitantes_agent,
        )
        from google.adk.flows.llm_flows.agent_transfer import (
            _get_transfer_targets,
        )

        for especialista in (reservas_agent, visitantes_agent, regulamento_agent):
            assert especialista.parent_agent is concierge_agent
            alvos = [a.name for a in _get_transfer_targets(especialista)]
            assert alvos == ["concierge_agent"]

        alvos_raiz = [a.name for a in _get_transfer_targets(concierge_agent)]
        assert sorted(alvos_raiz) == [
            "regulamento_agent",
            "reservas_agent",
            "visitantes_agent",
        ]
