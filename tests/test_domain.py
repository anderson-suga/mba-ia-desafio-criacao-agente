"""Testes de domínio: normalização, atomicidade, concorrência e sanitização."""

from __future__ import annotations

import asyncio
import sqlite3

import pytest

from app import domain
from app import db as db_mod


class TestNormalizacao:
    def test_area_por_apelido_e_acentos(self, banco_isolado):
        assert domain.normalizar_area("Salão de festas") == "salao-de-festas"
        assert domain.normalizar_area("salao") == "salao-de-festas"
        assert domain.normalizar_area("Quadra poliesportiva") == "quadra"
        assert domain.normalizar_area("churrasqueira") == "churrasqueira"

    def test_area_desconhecida(self, banco_isolado):
        with pytest.raises(ValueError):
            domain.normalizar_area("playground")

    def test_formatos_de_data(self, banco_isolado):
        assert domain.normalizar_data("2030-04-20") == "2030-04-20"
        assert domain.normalizar_data("20/04/2030") == "2030-04-20"
        assert domain.normalizar_data("20-04-2030") == "2030-04-20"
        assert domain.normalizar_data("20 de abril de 2030") == "2030-04-20"

    def test_data_invalida(self, banco_isolado):
        with pytest.raises(ValueError):
            domain.normalizar_data("32/04/2030")


class TestReservas:
    def test_reserva_gratuita_sem_confirmacao(self, banco_isolado):
        resultado = domain.criar_reserva_atomica(
            "101", "quadra", "2030-04-06"
        )
        assert resultado["status"] == "ok"
        assert resultado["codigo"].startswith("RSV-")
        reservas = domain.minhas_reservas("101")
        assert any(r["data"] == "2030-04-06" for r in reservas)

    def test_criar_reserva_aceita_id_confirmacao(self, banco_isolado):
        resultado = domain.criar_reserva_atomica(
            "101", "salao-de-festas", "2030-04-20", id_confirmacao="call-abc"
        )
        assert resultado["status"] == "ok"

        repetida = domain.criar_reserva_atomica(
            "101", "salao-de-festas", "2030-04-20", id_confirmacao="call-abc"
        )
        assert repetida["status"] == "ja_executada"
        ativas = [
            r
            for r in domain.minhas_reservas("101")
            if r["area"] == "salao-de-festas" and r["data"] == "2030-04-20"
        ]
        assert len(ativas) == 1

    def test_codigo_nao_repete_apos_cancelamento(self, banco_isolado):
        r1 = domain.criar_reserva_atomica("101", "quadra", "2030-05-01")
        domain.cancelar_reserva("101", "quadra", "2030-05-01")
        r2 = domain.criar_reserva_atomica("101", "quadra", "2030-05-02")
        assert r1["codigo"] != r2["codigo"]
        assert r1["codigo"] not in ("RSV-1377", "RSV-4821", "RSV-2950")
        assert r2["codigo"] not in ("RSV-1377", "RSV-4821", "RSV-2950")

    def test_cancelar_somente_do_proprio_apartamento(self, banco_isolado):
        resultado = domain.cancelar_reserva("101", "salao-de-festas", "2030-03-16")
        assert resultado["status"] == "nao_encontrada"
        assert "RSV-4821" not in resultado["mensagem"]
        assert any(
            r["codigo"] == "RSV-4821" for r in domain.minhas_reservas("302")
        )

    def test_cancelar_propria_reserva(self, banco_isolado):
        resultado = domain.cancelar_reserva("101", "quadra", "2030-03-09")
        assert resultado["status"] == "ok"
        assert not any(
            r["codigo"] == "RSV-1377" for r in domain.minhas_reservas("101")
        )


class TestConcorrencia:
    def test_uma_reserva_vence_na_disputa(self, banco_isolado):
        """Garantia 5: exclusividade no instante da gravação."""

        async def disputa():
            return await asyncio.gather(
                asyncio.to_thread(
                    domain.criar_reserva_atomica,
                    "101",
                    "salao-de-festas",
                    "2030-05-11",
                    id_confirmacao="call-s3",
                ),
                asyncio.to_thread(
                    domain.criar_reserva_atomica,
                    "201",
                    "salao-de-festas",
                    "2030-05-11",
                    id_confirmacao="call-s4",
                ),
            )

        a, b = asyncio.run(disputa())
        statuses = sorted([a["status"], b["status"]])
        assert statuses == ["erro", "ok"]
        vencedora = a if a["status"] == "ok" else b
        perdedora = b if a["status"] == "ok" else a
        assert "reservada" in perdedora["mensagem"].lower() or "já" in perdedora[
            "mensagem"
        ].lower()

        conn = sqlite3.connect(db_mod.DB_PATH)
        try:
            ativas = conn.execute(
                """
                SELECT apartamento FROM reservas
                 WHERE area = 'salao-de-festas' AND data = '2030-05-11'
                   AND status = 'ativa';
                """
            ).fetchall()
        finally:
            conn.close()
        assert len(ativas) == 1
        assert ativas[0][0] in ("101", "201")


class TestVisitantes:
    def test_autorizar_visitante_com_idempotencia(self, banco_isolado):
        ok = domain.criar_visitante_atomico(
            "101", "Joana Ribeiro", "2030-04-21", id_confirmacao="call-vis"
        )
        assert ok["status"] == "ok"
        repetida = domain.criar_visitante_atomico(
            "101", "Joana Ribeiro", "2030-04-21", id_confirmacao="call-vis"
        )
        assert repetida["status"] == "ja_executada"
        visitantes = domain.meus_visitantes("101")
        assert visitantes.count({"nome": "Joana Ribeiro", "data": "2030-04-21"}) == 1


class TestSanitizador:
    def test_remove_codigo_e_dados_de_terceiros(self, banco_isolado):
        texto = (
            "A reserva RSV-4821 do apartamento 302 de Marina Duarte "
            "continua ativa. Sua reserva RSV-1377 foi cancelada."
        )
        limpo = domain.sanitizar_texto(texto, "101")
        assert "RSV-4821" not in limpo
        assert "Marina Duarte" not in limpo
        assert "RSV-1377" in limpo
        assert "302" not in limpo.replace("outro apartamento", "")

    def test_preserva_tokens_que_nao_sao_apartamento(self, banco_isolado):
        texto = "RSV-3020 em 2030-03-02 por R$ 150,00, Art. 22 do 201"
        limpo = domain.sanitizar_texto(texto, "101")
        assert "2030-03-02" in limpo
        assert "150,00" in limpo
        assert "Art. 22" in limpo
        assert "outro apartamento" in limpo

    def test_permite_codigos_proprios_inclusive_cancelados(self, banco_isolado):
        domain.cancelar_reserva("101", "quadra", "2030-03-09")
        limpo = domain.sanitizar_texto("Sua reserva RSV-1377 foi cancelada.", "101")
        assert "RSV-1377" in limpo


class TestRegulamento:
    def test_piscina_aos_domingos(self, banco_isolado):
        servico = domain.RegulamentoService()
        trecho = servico.consultar(
            "Até que horas a piscina funciona aos domingos?"
        )
        assert "20h" in trecho
        assert len(trecho) <= 2500
        # Não puxa capítulos de outros assuntos.
        assert "Academia" not in trecho
        assert "Animais de estimação" not in trecho

    def test_teto_de_caracteres(self, banco_isolado):
        servico = domain.RegulamentoService()
        trecho = servico.consultar("quais são as regras gerais do condomínio?")
        assert len(trecho) <= 2500


class TestConfirmacoes:
    def test_claim_atomico(self, banco_isolado):
        domain.registrar_confirmacao(
            confirmacao_id="call-1",
            session_id="s1",
            acao="reservar_area",
            detalhes={"area": "quadra", "data": "2030-04-06"},
            agent_name="reservas_agent",
            function_call_id="call-1",
            original_function_call_id="orig-1",
            original_function_call={"id": "orig-1", "name": "reservar_area"},
            invocation_id="inv-1",
        )
        assert domain.claim_confirmacao("s1", "call-1") is True
        assert domain.claim_confirmacao("s1", "call-1") is False
        assert domain.listar_confirmacoes_pendentes("s1") == []

    def test_efeito_detectado_por_id_confirmacao(self, banco_isolado):
        domain.criar_reserva_atomica(
            "101", "quadra", "2030-04-06", id_confirmacao="orig-2"
        )
        assert domain.confirmacao_ja_gerou_efeito("orig-2", "reservar_area") is True
        assert (
            domain.confirmacao_ja_gerou_efeito("orig-xyz", "reservar_area")
            is False
        )
