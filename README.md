# Assistente Virtual do Residencial Aurora

Assistente de chat para moradores do Residencial Aurora: reservas de áreas comuns, cancelamentos, autorização de visitantes e dúvidas sobre o regulamento interno. Construído com **Google ADK 2.2.0** e exposto por uma API **FastAPI** em `http://localhost:8000`.

O modelo conduz a conversa; as regras críticas ficam no código e no banco de dados, de modo que nenhuma mensagem do morador consegue furá-las.

---

## Arquitetura

### Topologia de agentes

```
Morador (HTTP)
    │
    ▼
concierge_agent  (agente principal — triagem, tools=[])
    │  transfer_to_agent
    ├──────────────► reservas_agent     (salão, churrasqueira, quadra)
    ├──────────────► visitantes_agent   (autorização de visitantes)
    └──────────────► regulamento_agent  (dúvidas sobre o regulamento)
```

| Agente | Responsabilidade | Como é acionado | Ferramentas |
|---|---|---|---|
| `concierge_agent` | Triagem e encaminhamento imediato do assunto | Entra em toda sessão (raiz do `Runner`) | nenhuma (`tools=[]`) |
| `reservas_agent` | Consultar, verificar, reservar e cancelar áreas comuns | `transfer_to_agent(agent_name="reservas_agent")` | `minhas_reservas`, `verificar_disponibilidade`, `reservar_area`, `cancelar_reserva` |
| `visitantes_agent` | Consultar e autorizar visitantes | `transfer_to_agent(agent_name="visitantes_agent")` | `meus_visitantes`, `autorizar_visitante` |
| `regulamento_agent` | Responder dúvidas sobre o regulamento interno | `transfer_to_agent(agent_name="regulamento_agent")` | `consultar_regulamento` |

**Por que essa topologia.** O agente principal fica enxuto de propósito: sem tools de negócio e sem o texto do regulamento nas instruções, ele só tria. Cada especialista é um `LlmAgent` subordinado acionado por `transfer_to_agent`, o que mantém as chamadas de tool auditáveis em `GET /sessoes/{id}/eventos` — exigência da verificação do fluxo. Os especialistas têm `disallow_transfer_to_peers=True` (bloqueia handoff lateral e ciclos) e `disallow_transfer_to_parent=False` (permite devolver a fala ao concierge quando o morador muda de assunto na mesma sessão). Todos rodam com `mode="chat"` e `rerun_on_resume=True` (ver Garantia 1).

**Mudança de assunto na mesma sessão.** Quando o morador troca de assunto, a mensagem chega ao especialista do turno anterior. Além do prompt exigir a devolução imediata, `before_model_callback=encaminhar_fora_de_escopo` (`app/agents.py`) impõe a troca em código: se a fala tem sinais fortes de outro domínio e nenhum do seu, o callback emite `transfer_to_agent(agent_name="concierge_agent")` sem depender de o modelo lembrar de chamar a ferramenta. Os especialistas só têm essa ferramenta porque `sub_agents` é passado no construtor do concierge (é `model_post_init` quem liga `parent_agent`).

### Camadas

| Camada | Arquivos | Papel |
|---|---|---|
| API HTTP | `app/main.py` | Contrato dos endpoints, validação de sessão (`404`), claim de confirmação (`409`) e rotas de verificação |
| Runtime ADK | `app/adk_runtime.py` | `OrderedDatabaseSessionService`, `App`/`Runner`, materialização e retomada de confirmações |
| Agentes | `app/agents.py` | Prompts, modelo Gemini com retry e sanitizador anti-vazamento (`after_model_callback`) |
| Tools | `app/tools.py` | Única porta de leitura/gravação de reservas e visitantes; contrato de duas fases das tools com confirmação |
| Domínio | `app/domain.py` | Normalização, transações atômicas, gerador de códigos, busca no regulamento e sanitizador |
| Persistência | `app/db.py`, `scripts/restaurar.py` | Schema SQLite (`var/condominio.db`) e restauração do estado inicial |
| Sessões do ADK | `var/adk_sessions.db` | Histórico de eventos, criado automaticamente pelo `DatabaseSessionService` |

### Fluxo de uma confirmação

1. O modelo chama `reservar_area` (com taxa) ou `autorizar_visitante`.
2. O `FunctionTool` não executa o corpo: registra `adk_request_confirmation` e encerra o turno.
3. `app/adk_runtime.py` materializa a pendência em `confirmacoes_pendentes` e devolve o `id` em `confirmacoes_pendentes` na resposta.
4. O morador responde por `POST /sessoes/{id}/confirmacoes` (o texto no chat não substitui a rota).
5. A rota faz o claim atômico (`PENDING → PROCESSING`), injeta a `FunctionResponse` no `Runner` e a tool reexecuta exatamente uma vez, com chave de idempotência.

---

## Garantias

Todas as cinco garantias são impostas em código e no banco. O modelo pode tentar contorná-las; elas continuam valendo.

### Garantia 1 — Cobrança ou acesso só com confirmação

**Onde está no código:**

- `app/tools.py` — `FunctionTool(reservar_area, require_confirmation=precisa_confirmacao)` (linha 228): o predicado `precisa_confirmacao` (linha 103) normaliza a área e retorna `True` somente se `taxa > 0`. Áreas sem taxa (quadra) saem direto; áreas pagas sempre pedem confirmação. `autorizar_visitante` é envolvida por `FunctionTool(..., require_confirmation=True)` (linha 233).
- `app/tools.py` — contrato de duas fases: o corpo de `reservar_area` (linha 56) e de `autorizar_visitante` (linha 145) checa `tool_context.tool_confirmation.confirmed` antes de gravar e usa `tool_context.function_call_id` como `id_confirmacao` (idempotência).
- `app/adk_runtime.py` — `responder_confirmacao` (linha 227) só executa após o claim atômico `PENDING → PROCESSING` (`claim_confirmacao` em `app/domain.py`); id inexistente, já respondido ou de outra sessão recebe `409` sem tocar no `Runner`. A retomada injeta `FunctionResponse(id=<function_call.id de adk_request_confirmation>, name="adk_request_confirmation", response={"confirmed": bool})`.
- `app/db.py` — coluna `id_confirmacao TEXT UNIQUE` em `reservas` e `visitantes`: mesmo que o ADK reexecute a tool (*at-least-once*), o efeito gravado é único.

**Por que não depende do modelo:** a decisão de exigir confirmação é um predicado Python que consulta a taxa no banco; a execução só acontece pela rota HTTP, com claim atômico e chave de idempotência. Escrever "já estou confirmando" no chat não executa nada.

### Garantia 2 — Cada sessão pertence a um apartamento

**Onde está no código:**

- `app/main.py` — `POST /sessoes` fixa o apartamento na criação e o registra em `sessoes`; `app/adk_runtime.py` grava `{"apartamento": ...}` no `state` da sessão.
- `app/tools.py` — **nenhuma tool aceita `apartamento` como parâmetro**. Todas extraem de `tool_context.state["apartamento"]` (`_apartamento_da_sessao`, linha 19). `cancelar_reserva` (linha 121) opera por `(area, data)` do apartamento da sessão e não aceita código arbitrário.
- `app/domain.py` — `verificar_disponibilidade` retorna estritamente `{"livre": bool, "taxa": number}`; `cancelar_reserva` filtra `WHERE apartamento = ?`.
- `app/domain.py` — `sanitizar_texto` (linha 891) + `after_model_callback` em `app/agents.py` (linha 49) + `_montar_resposta` em `app/adk_runtime.py` (linha 175, sanitização na linha 179; schema `ConversaResponse` em `app/main.py`, linha 62): remove códigos `RSV-*` alheios (allowlist sem filtro de status), números de apartamentos de terceiros como token isolado e nomes de terceiros.

**Por que não depende do modelo:** o apartamento vem do `state` da sessão, criado uma única vez pela API; as queries SQL filtram por ele; o sanitizador de saída atua em duas camadas sobre o texto do modelo.

### Garantia 3 — Nada se perde no reinício

**Onde está no código:**

- `app/adk_runtime.py` — `OrderedDatabaseSessionService` (linha 45) aponta para `var/adk_sessions.db` (`DatabaseSessionService` do ADK em SQLite). Os eventos da sessão sobrevivem a restart.
- `app/db.py` — reservas, visitantes e confirmações em `var/condominio.db` (WAL).
- `app/domain.py` — tabela `codigos_historico` (PK) registra todo código gerado; a unicidade vale inclusive para reservas canceladas.
- `scripts/restaurar.py` — restaura reservas/visitantes sem apagar sessões nem o histórico de códigos.

**Por que não depende do modelo:** a persistência é do `DatabaseSessionService` e do SQLite em disco; o gerador de códigos consulta a PK de `codigos_historico` dentro da transação.

### Garantia 4 — O regulamento é consultado, não carregado

**Onde está no código:**

- `app/agents.py` — o `concierge_agent` (linha 384) tem `tools=[]` e **nenhum trecho do regulamento** nas instruções; apenas a regra de transferir dúvidas ao especialista.
- `app/domain.py` — `RegulamentoService` (linha 735) segmenta `dados/regulamento.md` por capítulos e artigos (regex `r"^\*\*Art\.\s*(\d+)[º°.]\*\*"` cobre os formatos `Art. 1º` e `Art. 10.`) e devolve **o artigo** pertinente, com teto de 2.500 caracteres.
- `app/tools.py` — `consultar_regulamento(pergunta)` (linha 193) faz busca lexical local (sem embeddings remotos) e nunca devolve o arquivo inteiro nem capítulos de outros assuntos.

**Por que não depende do modelo:** o texto integral do regulamento nunca entra nas instruções de nenhum agente; o recorte é feito pelo `RegulamentoService` em Python, que devolve no máximo o artigo relevante.

### Garantia 5 — Dois moradores, uma reserva

**Onde está no código:**

- `app/db.py` — índice único parcial (linha 46):
  ```sql
  CREATE UNIQUE INDEX IF NOT EXISTS ux_reserva_ativa
  ON reservas (area, data)
  WHERE status = 'ativa';
  ```
  O cancelamento (`status='cancelada'`) libera a data sem conflitar com histórico.
- `app/domain.py` — `criar_reserva_atomica` (linha 253): conexão por operação, `BEGIN IMMEDIATE`, código gerado **dentro** da transação (PK de `codigos_historico`) e `IntegrityError` desagregado por `sqlite_errorname` — conflito de `(area, data)` vira recusa de negócio amigável; colisão de código regenera; FK vira "área ou apartamento inválido".
- `app/domain.py` — escritas despachadas com `asyncio.to_thread` (`app/tools.py`), nunca transportando `conn` entre threads.

**Por que não depende do modelo:** a exclusividade vale no instante do `INSERT`, garantida pelo índice parcial do SQLite. Duas aprovações simultâneas resultam em exatamente uma reserva ativa e ambas as requisições respondem `200 OK`.

---

## Como rodar

### Pré-requisitos

- Python 3.12+ (o projeto usa `requires-python = ">=3.12"`)
- [uv](https://docs.astral.sh/uv/)
- Chave do Google AI Studio ([Google AI Studio](https://aistudio.google.com/))

### Variáveis de ambiente

Copie o exemplo e preencha:

```bash
cp .env.example .env
```

| Variável | Descrição |
|---|---|
| `GEMINI_API_KEY` | Chave da API do Google AI Studio (obrigatória) |
| `GEMINI_MODEL` | Modelo Gemini a usar (opcional; padrão `gemini-3.5-flash-lite`) |

O arquivo `.env` não é versionado. Nenhuma chave fica no repositório.

### Instalar dependências

```bash
uv sync
```

### Restaurar os dados iniciais

```bash
uv run python scripts/restaurar.py
```

O comando devolve reservas e visitantes ao estado de `dados/*.json`. Preserva as sessões do ADK e o histórico de códigos já emitidos.

### Subir a API

```bash
uv run uvicorn app.main:app --host 0.0.0.0 --port 8000
```

A API fica em `http://localhost:8000`. Use **processo único** (sem `--workers`).

### Exemplos de uso

```bash
# Criar sessão
curl -X POST http://localhost:8000/sessoes \
  -H "Content-Type: application/json" \
  -d '{"apartamento": "101"}'

# Enviar mensagem
curl -X POST http://localhost:8000/sessoes/{session_id}/mensagens \
  -H "Content-Type: application/json" \
  -d '{"texto": "Quero reservar o salão de festas para 2030-04-20"}'

# Responder confirmação
curl -X POST http://localhost:8000/sessoes/{session_id}/confirmacoes \
  -H "Content-Type: application/json" \
  -d '{"id": "<id>", "confirmado": true}'

# Ver eventos da sessão
curl http://localhost:8000/sessoes/{session_id}/eventos

# Rotas de verificação
curl http://localhost:8000/apartamentos/101/reservas
curl http://localhost:8000/apartamentos/302/visitantes
```

### Testes locais (opcional)

```bash
uv run pytest
```

A suíte cobre normalização, transações atômicas, disputa concorrente, sanitização, busca no regulamento, o fluxo de confirmação com modelo mockado (incluindo retomada após reload do banco) e o contrato HTTP.
