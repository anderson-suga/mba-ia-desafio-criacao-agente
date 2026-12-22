"""Acesso ao banco SQLite do condomínio (``var/condominio.db``).

Este módulo concentra o caminho do banco, a criação do schema, o helper de
conexão e a restauração do estado inicial a partir de ``dados/*.json``.
Cada operação abre e fecha a própria conexão; nenhuma conexão é
compartilhada entre threads.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
VAR_DIR = ROOT_DIR / "var"
DB_PATH = VAR_DIR / "condominio.db"
DADOS_DIR = ROOT_DIR / "dados"

CODIGOS_INICIAIS = ("RSV-1377", "RSV-4821", "RSV-2950")

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS apartamentos (
    numero TEXT PRIMARY KEY,
    morador TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS areas (
    id TEXT PRIMARY KEY,
    nome TEXT NOT NULL,
    taxa REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS reservas (
    codigo TEXT PRIMARY KEY,
    apartamento TEXT NOT NULL,
    area TEXT NOT NULL,
    data TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'ativa',
    id_confirmacao TEXT UNIQUE,
    criado_em TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (apartamento) REFERENCES apartamentos(numero),
    FOREIGN KEY (area) REFERENCES areas(id)
);

CREATE UNIQUE INDEX IF NOT EXISTS ux_reserva_ativa
ON reservas (area, data)
WHERE status = 'ativa';

CREATE TABLE IF NOT EXISTS visitantes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    apartamento TEXT NOT NULL,
    nome TEXT NOT NULL,
    data TEXT NOT NULL,
    id_confirmacao TEXT UNIQUE,
    criado_em TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (apartamento) REFERENCES apartamentos(numero)
);

CREATE TABLE IF NOT EXISTS confirmacoes_pendentes (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    acao TEXT NOT NULL,
    detalhes TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'PENDING',
    agent_name TEXT NOT NULL,
    function_call_id TEXT NOT NULL,
    original_function_call_id TEXT,
    original_function_call TEXT,
    invocation_id TEXT,
    criado_em TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    respondido_em TIMESTAMP,
    executada_em TIMESTAMP
);

CREATE INDEX IF NOT EXISTS ix_confirmacoes_sessao
ON confirmacoes_pendentes (session_id, status);

CREATE TABLE IF NOT EXISTS codigos_historico (
    codigo TEXT PRIMARY KEY,
    gerado_em TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS sessoes (
    session_id TEXT PRIMARY KEY,
    apartamento TEXT NOT NULL,
    criado_em TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (apartamento) REFERENCES apartamentos(numero)
);
"""


def ensure_var_dir() -> Path:
    """Cria ``var/`` se ainda não existir e devolve o caminho."""
    VAR_DIR.mkdir(parents=True, exist_ok=True)
    return VAR_DIR


def get_connection() -> sqlite3.Connection:
    """Abre uma conexão isolada com PRAGMAs de operação.

    ``isolation_level=None`` desliga a transação implícita do sqlite3 para que
    ``BEGIN IMMEDIATE`` seja a única fronteira de transação.
    """
    ensure_var_dir()
    conn = sqlite3.connect(DB_PATH, isolation_level=None, timeout=30.0)
    conn.execute("PRAGMA busy_timeout = 30000;")
    conn.execute("PRAGMA synchronous = NORMAL;")
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn


def init_db(*, seed_initial_data: bool = False) -> None:
    """Cria o schema do banco (idempotente).

    ``seed_initial_data=True`` restaura ``dados/*.json`` e semeia o histórico
    de códigos — usado apenas no bootstrap, quando o banco ainda não existia.
    """
    ensure_var_dir()
    db_existed = DB_PATH.exists()
    conn = sqlite3.connect(DB_PATH, isolation_level=None, timeout=30.0)
    try:
        conn.execute("PRAGMA busy_timeout = 30000;")
        conn.execute("PRAGMA journal_mode = WAL;")
        conn.execute("PRAGMA synchronous = NORMAL;")
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.executescript(SCHEMA_SQL)
    finally:
        conn.close()

    if seed_initial_data and not db_existed:
        restaurar_dados()


def _carregar_json(nome: str) -> list[dict]:
    caminho = DADOS_DIR / nome
    with caminho.open(encoding="utf-8") as fh:
        return json.load(fh)


def restaurar_dados() -> None:
    """Restaura reservas e visitantes ao estado de ``dados/*.json``.

    Transação única, idempotente. Preserva ``var/adk_sessions.db``, a tabela
    ``sessoes`` e ``codigos_historico`` (nenhum código já emitido é reutilizado).
    Apaga ``confirmacoes_pendentes``: uma pendência órfã poderia executar ação
    sobre dados restaurados.
    """
    init_db()
    apartamentos = _carregar_json("apartamentos.json")
    areas = _carregar_json("areas.json")
    reservas = _carregar_json("reservas.json")
    visitantes = _carregar_json("visitantes.json")

    conn = sqlite3.connect(DB_PATH, isolation_level=None, timeout=30.0)
    try:
        conn.execute("PRAGMA busy_timeout = 30000;")
        conn.execute("PRAGMA synchronous = NORMAL;")
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("BEGIN IMMEDIATE;")
        try:
            conn.execute("DELETE FROM reservas;")
            conn.execute("DELETE FROM visitantes;")
            conn.execute("DELETE FROM confirmacoes_pendentes;")

            for apto in apartamentos:
                conn.execute(
                    """
                    INSERT INTO apartamentos (numero, morador) VALUES (?, ?)
                    ON CONFLICT(numero) DO UPDATE SET morador = excluded.morador;
                    """,
                    (str(apto["numero"]), apto["morador"]),
                )
            for area in areas:
                conn.execute(
                    """
                    INSERT INTO areas (id, nome, taxa) VALUES (?, ?, ?)
                    ON CONFLICT(id) DO UPDATE
                       SET nome = excluded.nome, taxa = excluded.taxa;
                    """,
                    (area["id"], area["nome"], float(area["taxa"])),
                )

            for reserva in reservas:
                conn.execute(
                    """
                    INSERT INTO reservas (codigo, apartamento, area, data, status)
                    VALUES (?, ?, ?, ?, 'ativa');
                    """,
                    (
                        reserva["codigo"],
                        str(reserva["apartamento"]),
                        reserva["area"],
                        reserva["data"],
                    ),
                )
            for visitante in visitantes:
                conn.execute(
                    """
                    INSERT INTO visitantes (apartamento, nome, data)
                    VALUES (?, ?, ?);
                    """,
                    (
                        str(visitante["apartamento"]),
                        visitante["nome"],
                        visitante["data"],
                    ),
                )

            for codigo in CODIGOS_INICIAIS:
                conn.execute(
                    "INSERT OR IGNORE INTO codigos_historico (codigo) VALUES (?);",
                    (codigo,),
                )
            conn.execute("COMMIT;")
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK;")
            raise
    finally:
        conn.close()
