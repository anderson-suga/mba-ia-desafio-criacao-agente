"""Testes do contrato HTTP da API (status codes e precedência de validação)."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app import adk_runtime, domain
from app import main as main_mod


@pytest.fixture()
def client(banco_isolado, monkeypatch):
    async def _sessao_existe(session_id: str) -> bool:
        return domain.obter_apartamento_sessao(session_id) is not None

    async def _criar_sessao(apartamento: str) -> str:
        session_id = f"sess-{apartamento}"
        domain.registrar_sessao(session_id, apartamento)
        return session_id

    async def _processar(session_id: str, texto: str):
        return {
            "resposta": f"eco: {texto}",
            "confirmacoes_pendentes": [],
        }

    async def _responder(session_id: str, confirmacao_id: str, confirmado: bool):
        if confirmacao_id != "id-valido":
            return None
        return {"resposta": "ok", "confirmacoes_pendentes": []}

    async def _eventos(session_id: str):
        return [{"id": "ev1", "author": "user"}]

    monkeypatch.setattr(adk_runtime, "sessao_existe", _sessao_existe)
    monkeypatch.setattr(adk_runtime, "criar_sessao", _criar_sessao)
    monkeypatch.setattr(adk_runtime, "processar_mensagem", _processar)
    monkeypatch.setattr(adk_runtime, "responder_confirmacao", _responder)
    monkeypatch.setattr(adk_runtime, "listar_eventos", _eventos)

    with TestClient(main_mod.app) as c:
        yield c


class TestCriarSessao:
    def test_apartamento_valido_retorna_201(self, client):
        resp = client.post("/sessoes", json={"apartamento": "101"})
        assert resp.status_code == 201
        assert "session_id" in resp.json()

    def test_apartamento_numerico_e_aceito(self, client):
        resp = client.post("/sessoes", json={"apartamento": 101})
        assert resp.status_code == 201

    def test_apartamento_inexistente_retorna_400(self, client):
        resp = client.post("/sessoes", json={"apartamento": "999"})
        assert resp.status_code == 400


class TestMensagens:
    def test_sessao_inexistente_retorna_404(self, client):
        resp = client.post(
            "/sessoes/nao-existe/mensagens", json={"texto": "oi"}
        )
        assert resp.status_code == 404

    def test_mensagem_valida_retorna_200(self, client):
        client.post("/sessoes", json={"apartamento": "101"})
        resp = client.post(
            "/sessoes/sess-101/mensagens", json={"texto": "olá"}
        )
        assert resp.status_code == 200
        corpo = resp.json()
        assert "resposta" in corpo
        assert isinstance(corpo["confirmacoes_pendentes"], list)


class TestConfirmacoes:
    def test_sessao_inexistente_tem_precedencia_404(self, client):
        """404 de sessão vem antes do 409 de confirmação."""
        resp = client.post(
            "/sessoes/nao-existe/confirmacoes",
            json={"id": "id-inexistente", "confirmado": True},
        )
        assert resp.status_code == 404

    def test_id_invalido_retorna_409(self, client):
        client.post("/sessoes", json={"apartamento": "101"})
        resp = client.post(
            "/sessoes/sess-101/confirmacoes",
            json={"id": "id-inexistente", "confirmado": True},
        )
        assert resp.status_code == 409

    def test_id_valido_retorna_200(self, client):
        client.post("/sessoes", json={"apartamento": "101"})
        resp = client.post(
            "/sessoes/sess-101/confirmacoes",
            json={"id": "id-valido", "confirmado": True},
        )
        assert resp.status_code == 200


class TestEventos:
    def test_sessao_inexistente_retorna_404(self, client):
        resp = client.get("/sessoes/nao-existe/eventos")
        assert resp.status_code == 404

    def test_sessao_valida_retorna_200(self, client):
        client.post("/sessoes", json={"apartamento": "101"})
        resp = client.get("/sessoes/sess-101/eventos")
        assert resp.status_code == 200
        assert isinstance(resp.json(), list)


class TestVerificacao:
    def test_reservas_iniciais_do_101(self, client):
        resp = client.get("/apartamentos/101/reservas")
        assert resp.status_code == 200
        codigos = [item["codigo"] for item in resp.json()]
        assert "RSV-1377" in codigos

    def test_visitantes_iniciais_do_302(self, client):
        resp = client.get("/apartamentos/302/visitantes")
        assert resp.status_code == 200
        nomes = [item["nome"] for item in resp.json()]
        assert "Marina Duarte" in nomes

    def test_apartamento_inexistente_retorna_lista_vazia(self, client):
        resp = client.get("/apartamentos/999/reservas")
        assert resp.status_code == 200
        assert resp.json() == []
