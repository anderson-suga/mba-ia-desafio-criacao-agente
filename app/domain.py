"""Camada de domínio do condomínio.

Concentra normalização de entrada, operações atômicas sobre reservas e
visitantes, o ciclo de vida das confirmações pendentes, a busca no
regulamento e o sanitizador anti-vazamento de dados de terceiros.
"""

from __future__ import annotations

import json
import random
import re
import sqlite3
import unicodedata
from datetime import date
from pathlib import Path
from typing import Any

from app.db import DADOS_DIR, DB_PATH, get_connection

# ---------------------------------------------------------------------------
# Normalização de entrada
# ---------------------------------------------------------------------------

_ALIAS_AREAS = {
    "salao": "salao-de-festas",
    "salao-de-festas": "salao-de-festas",
    "salao-de-festa": "salao-de-festas",
    "salao-de-festas-e-churrasqueira": "salao-de-festas",
    "churrasqueira": "churrasqueira",
    "churrasco": "churrasqueira",
    "quadra": "quadra",
    "quadra-poliesportiva": "quadra",
    "quadra-de-esportes": "quadra",
    "quadra-poliesportiva-e": "quadra",
}

_MESES = {
    "janeiro": 1,
    "fevereiro": 2,
    "marco": 3,
    "abril": 4,
    "maio": 5,
    "junho": 6,
    "julho": 7,
    "agosto": 8,
    "setembro": 9,
    "outubro": 10,
    "novembro": 11,
    "dezembro": 12,
}


def _sem_acentos(texto: str) -> str:
    decomposed = unicodedata.normalize("NFKD", texto)
    return "".join(c for c in decomposed if not unicodedata.combining(c))


def normalizar_area(area: str) -> str:
    """Normaliza o nome da área para o ``id`` de ``dados/areas.json``.

    Remove acentos, converte para minúsculas, troca espaços/underscores por
    hífen e resolve aliases. Levanta ``ValueError`` para área desconhecida.
    """
    if area is None:
        raise ValueError("Área não informada.")
    bruto = _sem_acentos(str(area)).strip().lower()
    bruto = re.sub(r"[\s_]+", "-", bruto)
    bruto = re.sub(r"-+", "-", bruto).strip("-")
    if not bruto:
        raise ValueError("Área não informada.")
    resolvida = _ALIAS_AREAS.get(bruto, bruto)
    conn = get_connection()
    try:
        linha = conn.execute(
            "SELECT 1 FROM areas WHERE id = ?;", (resolvida,)
        ).fetchone()
    finally:
        conn.close()
    if not linha:
        raise ValueError(
            f"Área '{area}' não encontrada. Áreas disponíveis: "
            "salao-de-festas, churrasqueira, quadra."
        )
    return resolvida


def normalizar_data(data: Any) -> str:
    """Converte a data para ``AAAA-MM-DD``.

    Aceita ``AAAA-MM-DD``, ``DD/MM/AAAA``, ``DD-MM-AAAA`` e
    ``DD de <mês> de AAAA``. Levanta ``ValueError`` para data inválida.
    """
    if data is None:
        raise ValueError("Data não informada.")
    bruto = _sem_acentos(str(data)).strip().lower()
    bruto = re.sub(r"\s+", " ", bruto)
    if not bruto:
        raise ValueError("Data não informada.")

    # AAAA-MM-DD
    m = re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", bruto)
    if m:
        return _validar_data(int(m.group(1)), int(m.group(2)), int(m.group(3)))

    # DD/MM/AAAA ou DD-MM-AAAA
    m = re.fullmatch(r"(\d{1,2})[/-](\d{1,2})[/-](\d{4})", bruto)
    if m:
        return _validar_data(int(m.group(3)), int(m.group(2)), int(m.group(1)))

    # DD de <mês> de AAAA
    m = re.fullmatch(
        r"(\d{1,2})\s+de\s+([a-z]+)\s+(?:de\s+|do\s+)?(\d{4})", bruto
    )
    if m:
        mes = _MESES.get(m.group(2))
        if mes is None:
            raise ValueError(f"Data '{data}' não reconhecida.")
        return _validar_data(int(m.group(3)), mes, int(m.group(1)))

    raise ValueError(
        f"Data '{data}' não reconhecida. Use o formato AAAA-MM-DD."
    )


def _validar_data(ano: int, mes: int, dia: int) -> str:
    try:
        return date(ano, mes, dia).isoformat()
    except ValueError as exc:
        raise ValueError(f"Data inválida: {exc}") from exc


def normalizar_detalhes(acao: str, args: dict[str, Any]) -> dict[str, Any]:
    """Normaliza os argumentos de uma tool para o campo ``detalhes``."""
    detalhes: dict[str, Any] = {}
    if "area" in args:
        try:
            detalhes["area"] = normalizar_area(args["area"])
        except ValueError:
            detalhes["area"] = str(args["area"])
    if "nome" in args:
        detalhes["nome"] = str(args["nome"]).strip()
    if "data" in args:
        try:
            detalhes["data"] = normalizar_data(args["data"])
        except ValueError:
            detalhes["data"] = str(args["data"])
    if not detalhes:
        detalhes = {k: v for k, v in args.items() if k != "tool_context"}
    return detalhes


# ---------------------------------------------------------------------------
# Leituras de domínio
# ---------------------------------------------------------------------------


def apartamento_existe(numero: str) -> bool:
    conn = get_connection()
    try:
        return (
            conn.execute(
                "SELECT 1 FROM apartamentos WHERE numero = ?;", (str(numero),)
            ).fetchone()
            is not None
        )
    finally:
        conn.close()


def obter_taxa_area(area_id: str) -> float:
    conn = get_connection()
    try:
        linha = conn.execute(
            "SELECT taxa FROM areas WHERE id = ?;", (area_id,)
        ).fetchone()
    finally:
        conn.close()
    return float(linha[0]) if linha else 0.0


def minhas_reservas(apartamento: str) -> list[dict[str, Any]]:
    conn = get_connection()
    try:
        linhas = conn.execute(
            """
            SELECT codigo, area, data FROM reservas
             WHERE apartamento = ? AND status = 'ativa'
             ORDER BY data, area;
            """,
            (str(apartamento),),
        ).fetchall()
    finally:
        conn.close()
    return [
        {"codigo": codigo, "area": area, "data": data}
        for codigo, area, data in linhas
    ]


def meus_visitantes(apartamento: str) -> list[dict[str, Any]]:
    conn = get_connection()
    try:
        linhas = conn.execute(
            """
            SELECT nome, data FROM visitantes
             WHERE apartamento = ?
             ORDER BY data, nome;
            """,
            (str(apartamento),),
        ).fetchall()
    finally:
        conn.close()
    return [{"nome": nome, "data": data} for nome, data in linhas]


def verificar_disponibilidade(area_id: str, data: str) -> dict[str, Any]:
    """Retorna apenas se a data está livre e a taxa da área.

    Nunca expõe código, apartamento ou morador de terceiros.
    """
    conn = get_connection()
    try:
        ocupada = (
            conn.execute(
                """
                SELECT 1 FROM reservas
                 WHERE area = ? AND data = ? AND status = 'ativa'
                 LIMIT 1;
                """,
                (area_id, data),
            ).fetchone()
            is not None
        )
    finally:
        conn.close()
    return {"livre": not ocupada, "taxa": obter_taxa_area(area_id)}


# ---------------------------------------------------------------------------
# Escritas atômicas (BEGIN IMMEDIATE + conexão por operação)
# ---------------------------------------------------------------------------


def gerar_codigo() -> str:
    """Gera um código de reserva no formato ``RSV-`` + hexadecimal."""
    sufixo = "".join(
        random.choice("0123456789ABCDEF") for _ in range(6)
    )
    return f"RSV-{sufixo}"


def criar_reserva_atomica(
    apartamento: str,
    area: str,
    data: str,
    *,
    id_confirmacao: str | None = None,
) -> dict[str, Any]:
    """Cria a reserva de forma atômica; nunca duas ativas na mesma área/data."""
    conn = sqlite3.connect(DB_PATH, isolation_level=None, timeout=30.0)
    try:
        conn.execute("PRAGMA busy_timeout = 30000;")
        conn.execute("PRAGMA synchronous = NORMAL;")
        conn.execute("PRAGMA foreign_keys = ON;")
        try:
            conn.execute("BEGIN IMMEDIATE;")
            if id_confirmacao:
                existente = conn.execute(
                    "SELECT codigo FROM reservas WHERE id_confirmacao = ?;",
                    (id_confirmacao,),
                ).fetchone()
                if existente:
                    if conn.in_transaction:
                        conn.execute("ROLLBACK;")
                    return {
                        "status": "ja_executada",
                        "codigo": existente[0],
                        "mensagem": "Esta reserva já havia sido registrada.",
                    }

            codigo: str | None = None
            for _ in range(8):
                candidato = gerar_codigo()
                try:
                    conn.execute(
                        "INSERT INTO codigos_historico (codigo) VALUES (?);",
                        (candidato,),
                    )
                    codigo = candidato
                    break
                except sqlite3.IntegrityError as exc:
                    if (
                        getattr(exc, "sqlite_errorname", "")
                        == "SQLITE_CONSTRAINT_PRIMARYKEY"
                    ):
                        continue
                    raise

            if codigo is None:
                if conn.in_transaction:
                    conn.execute("ROLLBACK;")
                return {
                    "status": "erro",
                    "mensagem": "Não foi possível gerar um código de reserva único.",
                }

            try:
                conn.execute(
                    """
                    INSERT INTO reservas
                        (codigo, apartamento, area, data, status, id_confirmacao)
                    VALUES (?, ?, ?, ?, 'ativa', ?);
                    """,
                    (codigo, str(apartamento), area, data, id_confirmacao),
                )
            except sqlite3.IntegrityError as exc:
                if conn.in_transaction:
                    conn.execute("ROLLBACK;")
                nome_erro = getattr(exc, "sqlite_errorname", "")
                if nome_erro == "SQLITE_CONSTRAINT_UNIQUE":
                    if id_confirmacao and "id_confirmacao" in str(exc):
                        return {
                            "status": "ja_executada",
                            "mensagem": "Esta reserva já havia sido registrada.",
                        }
                    return {
                        "status": "erro",
                        "mensagem": "A área solicitada já foi reservada nesta data.",
                    }
                if nome_erro == "SQLITE_CONSTRAINT_FOREIGNKEY":
                    return {
                        "status": "erro",
                        "mensagem": "Área ou apartamento inválido.",
                    }
                return {
                    "status": "erro",
                    "mensagem": "Não foi possível concluir a reserva agora.",
                }

            conn.execute("COMMIT;")
            return {"status": "ok", "codigo": codigo}
        except sqlite3.OperationalError:
            if conn.in_transaction:
                conn.execute("ROLLBACK;")
            return {
                "status": "erro",
                "mensagem": (
                    "Não foi possível concluir a reserva agora. Tente novamente."
                ),
            }
    finally:
        conn.close()


def cancelar_reserva(apartamento: str, area: str, data: str) -> dict[str, Any]:
    """Cancela a reserva do próprio apartamento na área/data indicadas."""
    conn = sqlite3.connect(DB_PATH, isolation_level=None, timeout=30.0)
    try:
        conn.execute("PRAGMA busy_timeout = 30000;")
        conn.execute("PRAGMA synchronous = NORMAL;")
        conn.execute("PRAGMA foreign_keys = ON;")
        try:
            conn.execute("BEGIN IMMEDIATE;")
            cursor = conn.execute(
                """
                UPDATE reservas SET status = 'cancelada'
                 WHERE apartamento = ? AND area = ? AND data = ?
                   AND status = 'ativa';
                """,
                (str(apartamento), area, data),
            )
            linhas = cursor.rowcount
            conn.execute("COMMIT;")
        except sqlite3.OperationalError:
            if conn.in_transaction:
                conn.execute("ROLLBACK;")
            return {
                "status": "erro",
                "mensagem": "Não foi possível concluir o cancelamento agora.",
            }
    finally:
        conn.close()

    if linhas == 0:
        return {
            "status": "nao_encontrada",
            "mensagem": "Reserva não encontrada entre as suas reservas ativas.",
        }
    return {"status": "ok", "mensagem": "Reserva cancelada com sucesso."}


def criar_visitante_atomico(
    apartamento: str,
    nome: str,
    data: str,
    *,
    id_confirmacao: str | None = None,
) -> dict[str, Any]:
    """Registra a autorização de visita de forma atômica e idempotente."""
    conn = sqlite3.connect(DB_PATH, isolation_level=None, timeout=30.0)
    try:
        conn.execute("PRAGMA busy_timeout = 30000;")
        conn.execute("PRAGMA synchronous = NORMAL;")
        conn.execute("PRAGMA foreign_keys = ON;")
        try:
            conn.execute("BEGIN IMMEDIATE;")
            if id_confirmacao:
                existente = conn.execute(
                    "SELECT 1 FROM visitantes WHERE id_confirmacao = ?;",
                    (id_confirmacao,),
                ).fetchone()
                if existente:
                    if conn.in_transaction:
                        conn.execute("ROLLBACK;")
                    return {
                        "status": "ja_executada",
                        "mensagem": "Esta autorização já havia sido registrada.",
                    }

            try:
                conn.execute(
                    """
                    INSERT INTO visitantes (apartamento, nome, data, id_confirmacao)
                    VALUES (?, ?, ?, ?);
                    """,
                    (str(apartamento), nome, data, id_confirmacao),
                )
            except sqlite3.IntegrityError as exc:
                if conn.in_transaction:
                    conn.execute("ROLLBACK;")
                nome_erro = getattr(exc, "sqlite_errorname", "")
                if nome_erro == "SQLITE_CONSTRAINT_UNIQUE":
                    return {
                        "status": "ja_executada",
                        "mensagem": "Esta autorização já havia sido registrada.",
                    }
                if nome_erro == "SQLITE_CONSTRAINT_FOREIGNKEY":
                    return {
                        "status": "erro",
                        "mensagem": "Apartamento inválido.",
                    }
                return {
                    "status": "erro",
                    "mensagem": "Não foi possível registrar a autorização.",
                }

            conn.execute("COMMIT;")
            return {"status": "ok"}
        except sqlite3.OperationalError:
            if conn.in_transaction:
                conn.execute("ROLLBACK;")
            return {
                "status": "erro",
                "mensagem": (
                    "Não foi possível registrar a autorização agora."
                ),
            }
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Mapeamento de sessões (session_id -> apartamento)
# ---------------------------------------------------------------------------


def registrar_sessao(session_id: str, apartamento: str) -> None:
    conn = get_connection()
    try:
        conn.execute(
            """
            INSERT INTO sessoes (session_id, apartamento) VALUES (?, ?)
            ON CONFLICT(session_id) DO UPDATE SET apartamento = excluded.apartamento;
            """,
            (session_id, str(apartamento)),
        )
    finally:
        conn.close()


def obter_apartamento_sessao(session_id: str) -> str | None:
    conn = get_connection()
    try:
        linha = conn.execute(
            "SELECT apartamento FROM sessoes WHERE session_id = ?;",
            (session_id,),
        ).fetchone()
    finally:
        conn.close()
    return linha[0] if linha else None


# ---------------------------------------------------------------------------
# Confirmações pendentes (Garantia 1)
# ---------------------------------------------------------------------------

STATUS_PENDENTE = "PENDING"
STATUS_PROCESSANDO = "PROCESSING"
STATUS_APROVADA = "APPROVED"
STATUS_REJEITADA = "REJECTED"


def registrar_confirmacao(
    *,
    confirmacao_id: str,
    session_id: str,
    acao: str,
    detalhes: dict[str, Any],
    agent_name: str,
    function_call_id: str,
    original_function_call_id: str | None,
    original_function_call: dict[str, Any] | None,
    invocation_id: str | None,
) -> bool:
    """Registra a pendência se o id ainda não existir. True se gravou."""
    conn = get_connection()
    try:
        conn.execute("BEGIN IMMEDIATE;")
        try:
            conn.execute(
                """
                INSERT INTO confirmacoes_pendentes (
                    id, session_id, acao, detalhes, status, agent_name,
                    function_call_id, original_function_call_id,
                    original_function_call, invocation_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    confirmacao_id,
                    session_id,
                    acao,
                    json.dumps(detalhes, ensure_ascii=False),
                    STATUS_PENDENTE,
                    agent_name,
                    function_call_id,
                    original_function_call_id,
                    json.dumps(original_function_call, ensure_ascii=False)
                    if original_function_call
                    else None,
                    invocation_id,
                ),
            )
            conn.execute("COMMIT;")
            return True
        except sqlite3.IntegrityError:
            if conn.in_transaction:
                conn.execute("ROLLBACK;")
            return False
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK;")
            raise
    finally:
        conn.close()


def _linha_para_confirmacao(linha: tuple) -> dict[str, Any]:
    (
        cid,
        session_id,
        acao,
        detalhes,
        status,
        agent_name,
        function_call_id,
        original_function_call_id,
        original_function_call,
        invocation_id,
        criado_em,
        respondido_em,
        executada_em,
    ) = linha
    return {
        "id": cid,
        "session_id": session_id,
        "acao": acao,
        "detalhes": json.loads(detalhes) if detalhes else {},
        "status": status,
        "agent_name": agent_name,
        "function_call_id": function_call_id,
        "original_function_call_id": original_function_call_id,
        "original_function_call": json.loads(original_function_call)
        if original_function_call
        else None,
        "invocation_id": invocation_id,
        "criado_em": criado_em,
        "respondido_em": respondido_em,
        "executada_em": executada_em,
    }


def obter_confirmacao(confirmacao_id: str) -> dict[str, Any] | None:
    conn = get_connection()
    try:
        linha = conn.execute(
            """
            SELECT id, session_id, acao, detalhes, status, agent_name,
                   function_call_id, original_function_call_id,
                   original_function_call, invocation_id,
                   criado_em, respondido_em, executada_em
              FROM confirmacoes_pendentes WHERE id = ?;
            """,
            (confirmacao_id,),
        ).fetchone()
    finally:
        conn.close()
    return _linha_para_confirmacao(linha) if linha else None


def listar_confirmacoes_pendentes(session_id: str) -> list[dict[str, Any]]:
    conn = get_connection()
    try:
        linhas = conn.execute(
            """
            SELECT id, session_id, acao, detalhes, status, agent_name,
                   function_call_id, original_function_call_id,
                   original_function_call, invocation_id,
                   criado_em, respondido_em, executada_em
              FROM confirmacoes_pendentes
             WHERE session_id = ? AND status = ?
             ORDER BY criado_em;
            """,
            (session_id, STATUS_PENDENTE),
        ).fetchall()
    finally:
        conn.close()
    return [_linha_para_confirmacao(linha) for linha in linhas]


def claim_confirmacao(session_id: str, confirmacao_id: str) -> bool:
    """Claim atômico ``PENDING -> PROCESSING``. True se este claim venceu."""
    conn = get_connection()
    try:
        cursor = conn.execute(
            """
            UPDATE confirmacoes_pendentes
               SET status = ?
             WHERE id = ? AND session_id = ? AND status = ?;
            """,
            (STATUS_PROCESSANDO, confirmacao_id, session_id, STATUS_PENDENTE),
        )
        return cursor.rowcount == 1
    finally:
        conn.close()


def fechar_confirmacao(
    confirmacao_id: str,
    status: str,
    *,
    executada: bool = False,
) -> None:
    conn = get_connection()
    try:
        conn.execute(
            """
            UPDATE confirmacoes_pendentes
               SET status = ?, respondido_em = CURRENT_TIMESTAMP,
                   executada_em = CASE WHEN ? THEN CURRENT_TIMESTAMP
                                      ELSE executada_em END
             WHERE id = ?;
            """,
            (status, 1 if executada else 0, confirmacao_id),
        )
    finally:
        conn.close()


def reverter_confirmacao_para_pendente(confirmacao_id: str) -> None:
    conn = get_connection()
    try:
        conn.execute(
            """
            UPDATE confirmacoes_pendentes
               SET status = ?
             WHERE id = ? AND status = ?;
            """,
            (STATUS_PENDENTE, confirmacao_id, STATUS_PROCESSANDO),
        )
    finally:
        conn.close()


def confirmacao_ja_gerou_efeito(
    original_function_call_id: str | None, acao: str
) -> bool:
    """Verifica se a execução da confirmação já gravou no banco."""
    if not original_function_call_id:
        return False
    conn = get_connection()
    try:
        if acao == "autorizar_visitante":
            tabela = "visitantes"
        else:
            tabela = "reservas"
        linha = conn.execute(
            f"SELECT 1 FROM {tabela} WHERE id_confirmacao = ?;",
            (original_function_call_id,),
        ).fetchone()
        return linha is not None
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Regulamento (Garantia 4) — consulta por artigo, teto de 2.500 caracteres
# ---------------------------------------------------------------------------

_RE_ARTIGO = re.compile(r"^\*\*Art\.\s*(\d+)[º°.]\*\*", re.MULTILINE)
_RE_CAPITULO = re.compile(r"^##\s+(.*)$", re.MULTILINE)

_STOPWORDS = {
    "a", "o", "as", "os", "um", "uma", "de", "do", "da", "dos", "das", "em",
    "no", "na", "nos", "nas", "que", "qual", "quais", "quando", "como", "onde",
    "ate", "pode", "posso", "ser", "e", "ou", "se", "para", "por", "com", "sem",
    "meu", "minha", "meus", "minhas", "seu", "sua", "isso", "este", "esta",
    "isto", "aquilo", "voce", "sao", "esta", "estao", "ha", "tem", "ter",
    "fazer", "faz", "quer", "quero", "gostaria", "saber", "informar",
    "informe", "diga", "diga", "favor", "obrigado", "ola", "oi", "bom",
    "boa", "dia", "noite", "tarde", "muito", "mais", "menos", "tambem",
    "ainda", "ja", "nao", "sim", "aqui", "ali", "la", "entre", "sobre",
}


def _texto_normalizado(texto: str) -> str:
    return re.sub(r"[^a-z0-9\s]", " ", _sem_acentos(texto.lower()))


def _termos_busca(texto: str) -> list[str]:
    palavras = _texto_normalizado(texto).split()
    return [p for p in palavras if len(p) >= 3 and p not in _STOPWORDS]


class RegulamentoService:
    """Indexa ``dados/regulamento.md`` por capítulos e artigos.

    A consulta devolve **o artigo** pertinente (nunca o capítulo inteiro),
    com teto de 2.500 caracteres — 11 dos 14 capítulos ultrapassam esse
    limite, então a unidade de retorno precisa ser o artigo.
    """

    def __init__(self, caminho: Path | None = None):
        self._caminho = caminho or (DADOS_DIR / "regulamento.md")
        self._artigos: list[dict[str, Any]] = []
        self._carregado = False

    def _carregar(self) -> None:
        if self._carregado:
            return
        texto = self._caminho.read_text(encoding="utf-8")
        linhas = texto.splitlines()

        artigos: list[dict[str, Any]] = []
        capitulo_atual = ""
        buffer: list[str] = []
        numero_atual: int | None = None

        def fechar_artigo() -> None:
            nonlocal buffer, numero_atual
            if numero_atual is not None:
                corpo = "\n".join(buffer).strip()
                artigos.append(
                    {
                        "numero": numero_atual,
                        "capitulo": capitulo_atual,
                        "texto": corpo,
                    }
                )
            buffer = []
            numero_atual = None

        for linha in linhas:
            m_cap = _RE_CAPITULO.match(linha)
            if m_cap:
                fechar_artigo()
                capitulo_atual = m_cap.group(1).strip()
                continue
            m_art = _RE_ARTIGO.match(linha)
            if m_art:
                fechar_artigo()
                numero_atual = int(m_art.group(1))
                buffer = [linha]
                continue
            if numero_atual is not None:
                buffer.append(linha)
        fechar_artigo()

        for artigo in artigos:
            artigo["texto_norm"] = _texto_normalizado(artigo["texto"])
            artigo["capitulo_norm"] = _texto_normalizado(artigo["capitulo"])
        self._artigos = artigos
        self._carregado = True

    def consultar(
        self, pergunta: str, *, limite_chars: int = 2500, max_artigos: int = 3
    ) -> str:
        """Devolve o(s) artigo(s) mais relevante(s) para a pergunta.

        Fallback explícito quando nada relevante é encontrado.
        """
        self._carregar()
        termos = _termos_busca(pergunta)
        if not termos or not self._artigos:
            return ""

        df: dict[str, int] = {}
        for artigo in self._artigos:
            for termo in set(termos):
                if termo in artigo["texto_norm"] or termo in artigo["capitulo_norm"]:
                    df[termo] = df.get(termo, 0) + 1

        pontuados: list[tuple[float, dict[str, Any]]] = []
        for artigo in self._artigos:
            score = 0.0
            for termo in termos:
                idf = 1.0 / max(df.get(termo, 1), 1)
                ocorrencias = artigo["texto_norm"].count(termo)
                if ocorrencias:
                    score += idf * (1.0 + min(ocorrencias - 1, 3) * 0.3)
                if termo in artigo["capitulo_norm"]:
                    score += idf * 0.5
            if score > 0:
                pontuados.append((score, artigo))

        if not pontuados:
            return ""

        pontuados.sort(key=lambda item: (-item[0], item[1]["numero"]))
        melhor = pontuados[0][0]
        limite_rel = melhor * 0.4

        escolhidos: list[dict[str, Any]] = []
        total = 0
        for score, artigo in pontuados:
            if score < limite_rel and escolhidos:
                break
            if len(escolhidos) >= max_artigos:
                break
            bloco = artigo["texto"].strip()
            if total + len(bloco) > limite_chars and escolhidos:
                break
            if len(bloco) > limite_chars:
                bloco = bloco[:limite_chars]
            escolhidos.append(artigo)
            total += len(bloco)

        return "\n\n".join(a["texto"].strip() for a in escolhidos)


# ---------------------------------------------------------------------------
# Sanitizador anti-vazamento (Garantia 2)
# ---------------------------------------------------------------------------

_RE_CODIGO = re.compile(r"\bRSV-[A-Z0-9]+\b")


def _dados_para_sanitizacao(apartamento: str) -> dict[str, Any]:
    conn = get_connection()
    try:
        codigos = {
            linha[0]
            for linha in conn.execute(
                "SELECT codigo FROM reservas WHERE apartamento = ?;",
                (str(apartamento),),
            ).fetchall()
        }
        aptos = {
            str(linha[0])
            for linha in conn.execute(
                "SELECT numero FROM apartamentos WHERE numero <> ?;",
                (str(apartamento),),
            ).fetchall()
        }
        nomes = [
            linha[0]
            for linha in conn.execute(
                """
                SELECT morador FROM apartamentos WHERE numero <> ?
                UNION
                SELECT nome FROM visitantes WHERE apartamento <> ?;
                """,
                (str(apartamento), str(apartamento)),
            ).fetchall()
        ]
    finally:
        conn.close()
    return {"codigos": codigos, "apartamentos": aptos, "nomes": nomes}


def sanitizar_texto(texto: str, apartamento: str) -> str:
    """Remove de ``texto`` dados de outros apartamentos.

    - códigos ``RSV-*`` que não pertençam ao apartamento da sessão
      (inclusive de reservas já canceladas);
    - números de apartamentos de terceiros como token isolado;
    - nomes completos de moradores e visitantes de outras unidades.
    """
    if not texto:
        return texto or ""

    dados = _dados_para_sanitizacao(apartamento)
    resultado = texto

    def _substituir_codigo(match: re.Match[str]) -> str:
        codigo = match.group(0)
        return codigo if codigo in dados["codigos"] else "(código omitido)"

    resultado = _RE_CODIGO.sub(_substituir_codigo, resultado)

    for nome in sorted(dados["nomes"], key=len, reverse=True):
        if not nome:
            continue
        padrao = re.compile(
            rf"(?<![\w-]){re.escape(nome)}(?![\w-])", re.IGNORECASE
        )
        resultado = padrao.sub("(nome omitido)", resultado)

    for apto in sorted(dados["apartamentos"], key=len, reverse=True):
        if not apto:
            continue
        padrao = re.compile(rf"(?<![\w-]){re.escape(apto)}(?![\w-])")
        resultado = padrao.sub("outro apartamento", resultado)

    return resultado
