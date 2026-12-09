# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project context

Velox é um pipeline fullstack para atendimentos de socorro em pista. O operador informa a URL de uma sessão da Helena CRM + número da ficha; o sistema busca todas as mensagens, transcreve áudios, envia imagens ao Google Drive e gera um relatório técnico formal via agente de IA (Agno). O operador revisa o relatório no Quadro de Revisão.

O projeto é em **pt-BR**. Prompts, logs, mensagens de erro e textos da UI estão em português — manter ao editar.

## Run / build / dev commands

```bash
# Subir tudo (backend, celery_worker, frontend, redis)
docker compose up -d --build

# Logs do worker (stream mais útil)
docker compose logs -f celery_worker

# Criar usuário (CLI interativo)
docker compose exec backend python -m app.scripts.create_user

# Debug do Google Drive
docker compose exec backend python -m app.scripts.debug_gdrive

# Lint / build do frontend
cd frontend && npm run lint
cd frontend && npm run build
```

Endpoints: frontend em `http://localhost:5173`, FastAPI em `http://localhost:3000`, Swagger em `http://localhost:3000/docs`. Todas as rotas da API têm prefixo `/api` (ex: `http://localhost:3000/api/sessions/start`).

---

## Arquitetura

### Split FastAPI + Celery

A imagem do backend é única mas sobe como **dois serviços**:

- **`backend`** — servidor FastAPI. Endpoints em `app/api/{auth,sessions,center,audit}.py` são finos: validam input, persistem `SessionRecord` no SQLite e despacham tasks via `.delay(...)`.
- **`celery_worker`** — consome a fila Redis (`main-queue`) e executa as tasks pesadas em `app/services/tasks.py`.

Ambos acessam o mesmo **PostgreSQL** via SQLModel (`app/core/database.py`), configurado por `DATABASE_URL` (o `docker-compose.yml` injeta `postgresql://velox:...@postgres:5432/velox` em ambos os serviços). O default `sqlite:///./dev.db` em `config.py` só é usado se `DATABASE_URL` não estiver definida. O schema é criado automaticamente no startup do FastAPI (`lifespan` em `app/main.py`), seguido de **migrações incrementais** via `ALTER TABLE ... ADD COLUMN IF NOT EXISTS` (colunas adicionadas após a criação inicial das tabelas).

O Redis serve dois propósitos: broker/backend do Celery **e** armazenamento temporário de logs de pipeline e do `raw_content`.

### Pipeline de processamento (`process_session`)

Fluxo disparado pelo `POST /api/sessions/start`:

```
Helena API → mensagens paginadas → ordenadas por createdAt
  ↓
Loop de mensagens:
  TEXT  → [DD/MM/YYYY HH:MM:SS] [operador|prestador] texto
  AUDIO → download + Whisper transcription (se do_transcribe=True)
          → [DD/MM/YYYY HH:MM:SS] [operador|prestador] ÁUDIO (Transcrito): ...
  IMAGE → referência na timeline + upload ao Drive (se do_upload_images=True)
  ↓
raw_content salvo no Redis (TTL 7 dias) E na coluna session.raw_content (permanente)
Status → COMPLETED
  ↓
[opcional] Relatório com IA (se do_summary=True)
  ↓
[se do_upload_images=True] Upload de imagens ao Drive
  ↓
[se do_upload_images=True] Agenda sync_session_images (countdown=AUTO_SYNC_DELAY_SECONDS)
                            + cria ScheduledSync(status="PENDING") no SQLite
```

O Celery task é síncrono na boundary do Celery mas envolve um pipeline async via `asyncio.run(...)` — necessário porque os downloads usam `httpx` com streaming assíncrono.

### Filtro de mensagens BOT

Mensagens com `origin: "BOT"` são respostas automáticas do chatbot pré-atendimento. O pipeline detecta a **última** mensagem com esse campo antes de processar:

- `raw_content:{session_id}` (Redis) → timeline **completa** (todas as mensagens, incluindo BOT) — usada no export `.txt` e no relatório HTML
- `ai_content:{session_id}` (Redis, TTL 7d) → timeline apenas das mensagens **após** a última mensagem do bot — usada exclusivamente para `generate_summary()`

A `summarize_session` (acionamento manual) também prioriza `ai_content` com fallback para `raw_content`.

Se não houver nenhuma mensagem `origin=BOT`, ambos os conteúdos são idênticos.

### Formato da timeline (raw_content)

Cada linha segue o padrão:
```
[DD/MM/YYYY HH:MM:SS] [operador] texto
[DD/MM/YYYY HH:MM:SS] [prestador] ÁUDIO (Transcrito): transcrição
[DD/MM/YYYY HH:MM:SS] IMAGEM: nome_arquivo.jpg
```

- `direction: TO_HUB` → `[operador]`
- `direction: FROM_HUB` → `[prestador]`; em sessão de grupo (`type: GROUP` em `/v2/session/{id}`) → `[participante]`, pois a API da Helena não informa o remetente
- Mensagens apagadas (`status: DELETED`) são descartadas em `fetch_session_messages`
- Timestamp com segundos, fuso `America/Cuiaba`
- Fallback de timestamp: `createdAt || timestamp`
- Mensagens ordenadas por `createdAt` antes do loop

### Processamento paralelo

Vários atendimentos processam ao mesmo tempo (de um ou vários operadores). O worker roda com `--concurrency=${CELERY_CONCURRENCY:-10} -O fair` (docker-compose) e `worker_prefetch_multiplier=1` (`celery_app.py`), para que um pipeline longo não segure outras fichas na fila. Para aumentar a capacidade, defina `CELERY_CONCURRENCY` no `.env`. O único bloqueio é a mesma **ficha** em outra sessão ativa (409 em `/start`).

### Tasks Celery disponíveis

| Task | Gatilho | Descrição |
|---|---|---|
| `process_session` | `POST /api/sessions/start` | Pipeline completo (busca + mídias + agendamento auto-sync) |
| `summarize_session` | `POST /api/sessions/{id}/summarize` | Gera relatório com IA a partir do raw_content |
| `sync_session_images` | `POST /api/sessions/{id}/sync-images` ou agendamento automático | Re-busca mensagens, envia imagens novas ao Drive, marca ScheduledSync como COMPLETED |

### Status da sessão

```
PENDING → PROCESSING → COMPLETED
                    ↘ ERROR
                    ↘ CANCELLED

COMPLETED → SUMMARIZING → COMPLETED  (ao clicar "Resumir Relatório")
COMPLETED → SYNCING     → COMPLETED  (ao clicar "Enviar Novas Imagens" ou execução automática)
```

### Agente de IA (`app/agents/summarizer_agent.py`)

**Agente único** via Agno (`generate_summary`):

- **ReportAgent** — recebe a timeline com identificação de remetente (`[operador]`/`[prestador]`/`[participante]`) **e o bloco DADOS DO ATENDIMENTO** (cliente, tipo de ocorrência, serviço, cidade/UF, veículo localizado/recuperado — `center_service.ficha_context_for_ai`, buscado no Center pelo número da ficha; se o Center falhar, segue só com a conversa). O campo **OPERADOR SOLICITANTE** vem da **nota interna** da sessão na Helena (`GET /chat/v1/session/{id}/note` — a listagem de mensagens não traz notas): `velox.solicitante_from_notes` pega a primeira nota que começa com SR/SRA/SOLICITANTE/OPERADOR (ex.: "SR GUSTAVO REDIN DA NEXUS SOLUTIONS") e o agente usa só o nome. Sem essa nota, o agente identifica o solicitante pela conversa ou omite o nome. Escreve o resumo em **4 blocos rotulados**: `ACIONAMENTO:`, `ATUAÇÃO NO LOCAL:`, `RESULTADO:` e `ENCERRAMENTO:` (máx. 800 caracteres). O cliente é sempre a empresa contratante; o único nome de pessoa permitido é o do operador solicitante da central do cliente. O código (`generate_summary`) junta os blocos em **uma linha** e monta uma única movimentação PÚBLICA com a data e hora da última mensagem que não seja só foto ou vídeo:
  ```
  1. DD/MM/YYYY, HH:MM:SS — PÚBLICA — ACIONAMENTO: ... ATUAÇÃO NO LOCAL: ... RESULTADO: ... ENCERRAMENTO: ...
  ```
  O formato é obrigatório: o Center (`parse_summary_to_occurrences`), o Quadro de Revisão (`ReportLineEditor`) e o PDF público (`public_only`) leem linha a linha. No PDF, `_summary_line_html` separa os blocos pelos rótulos (um parágrafo por bloco, rótulo em negrito).
  Falha do provider de IA levanta exceção (o Agno devolve o erro como conteúdo) — nunca salvar o erro como relatório.

O provider de IA é configurado via `.env` (`AI_PROVIDER` + `AI_CHAT_MODEL`). Imports dos providers são lazy em `llm_factory.py` — apenas o provider configurado é carregado.

`TranscriberAgent` (`transcriber_agent.py`) usa exclusivamente OpenAI Whisper para STT.

### Google Drive (`app/services/gdrive.py`)

Suporta dois métodos de autenticação (nessa ordem):
1. **OAuth user** — `GOOGLE_DRIVE_CLIENT_ID` + `GOOGLE_DRIVE_CLIENT_SECRET` + `GOOGLE_DRIVE_REFRESH_TOKEN`
2. **Service Account** — `GOOGLE_SERVICE_ACCOUNT_FILE` (caminho do JSON)

Se nenhum estiver configurado: modo mock (retorna IDs falsos, nada é enviado).

`gdrive.py` só faz as chamadas brutas à API do Drive (`find_or_create_folder`, `_make_public`, `upload_file`). A **orquestração e o filtro de imagens ficam em `app/services/tasks.py`** (`_upload_images_from_messages`), não em `gdrive.py`.

**Filtro de intervalo de imagens** (em `tasks.py`): janela deslizante controlada por duas variáveis:
- `GDRIVE_IMAGE_INTERVAL_MINUTES` (padrão: 5) — duração da janela em minutos
- `GDRIVE_IMAGE_MAX_PER_INTERVAL` (padrão: 1) — máximo de imagens por janela

Implementado com `deque(maxlen=max_per_interval)` em `_upload_images_from_messages`. A janela fica cheia quando `len(upload_window) >= max_per_interval`; a próxima imagem só é aceita se `img_dt - upload_window[0] >= interval`. Delta negativo (imagens fora de ordem) é ignorado.

**Retry com backoff** (em `upload_file`): retenta automaticamente em erros HTTP 429/500/503 **e em erros de rede transitórios** (`socket.timeout`, `TimeoutError`, `ConnectionError`, `OSError`) com espera exponencial (2^attempt + jitter, até 5 tentativas). Os erros de rede não são `HttpError` e antes escapavam do retry quebrando o pipeline. Falha definitiva somente se esgotar as tentativas.

**Tolerância a falha de upload no pipeline** (em `tasks.py`): o upload de imagens em `process_session` roda dentro de `try/except` — se o Drive falhar (ex: timeout), o atendimento **permanece `COMPLETED`** (os dados já estão íntegros) e o sync automático agendado tentará reenviar as imagens depois.

### Re-checagem Automática de Imagens (ScheduledSync)

Ao final de `process_session` (quando `do_upload_images=True`), o sistema agenda automaticamente `sync_session_images` para rodar após `AUTO_SYNC_DELAY_SECONDS` (padrão: 10800s = 3h):

```python
scheduled_task = sync_session_images.apply_async(args=[session_id, ficha], countdown=delay)
# + persiste ScheduledSync(status="PENDING") no SQLite
```

Quando `sync_session_images` conclui (incluso via agendamento automático), todos os `ScheduledSync` com `status="PENDING"` para aquela sessão são marcados como `COMPLETED` no bloco `finally`.

Para cancelar antes da execução: `DELETE /api/sessions/scheduled-syncs/{id}` — chama `celery_app.control.revoke(task_id, terminate=True)` e marca `CANCELLED`.

**Teste local:** adicionar `AUTO_SYNC_DELAY_SECONDS=10` no `.env` para simular em 10 segundos.

### Endpoints de sessão

| Método | Endpoint | Descrição |
|---|---|---|
| GET | `/api/sessions` | Lista paginada de sessões (filtros `ficha`, `status`, `page`, `per_page`) — alimenta a página `/fichas` |
| GET | `/api/sessions/tracker?ids=a,b` | Status resumido em lote (último log, status, resumo) das sessões pedidas + todas as ativas do usuário — alimenta a fila do Dashboard |
| POST | `/api/sessions/start` | Inicia pipeline |
| GET | `/api/sessions/{id}/status` | Status + logs + resumo |
| POST | `/api/sessions/{id}/cancel` | Cancela |
| POST | `/api/sessions/{id}/summarize` | Gera relatório com IA |
| DELETE | `/api/sessions/{id}/summary` | Apaga resumo do banco |
| PUT | `/api/sessions/{id}/summary` | Salva rascunho editado (`summaryText`) |
| GET | `/api/sessions/{id}/report-html` | Página HTML do relatório (auth via cookie httpOnly; `?public_only=true` reenumera só linhas não-vazias; `?download=true` devolve o **PDF gerado no servidor** via WeasyPrint, com `Content-Disposition` `{ficha}.pdf` / `{ficha} - Público.pdf`) |
| POST | `/api/sessions/{id}/sync-images` | Sincroniza imagens novas |
| GET | `/api/sessions/{id}/export` | Download .txt (resumo + timeline) |
| GET | `/api/sessions/{id}/debug-messages` | JSON com mensagens texto brutas para debug |
| GET | `/api/sessions/scheduled-syncs` | Lista sincronizações automáticas pendentes |
| POST | `/api/sessions/scheduled-syncs/{id}/run-now` | Executa um sync agendado imediatamente |
| DELETE | `/api/sessions/scheduled-syncs/{id}` | Cancela sincronização agendada |

> **Roteamento:** `/scheduled-syncs` (rota estática) é processado corretamente por FastAPI mesmo declarado após `/{session_id}/...`, pois todos os demais endpoints têm sufixos literais (`/status`, `/cancel`, etc.) e não há ambiguidade.

> **`/report-html`:** usa `CurrentUserDep` (cookie httpOnly). A página é aberta em nova aba via `window.open` e o browser envia o cookie automaticamente — **não** passar o JWT em `?token=` (vetor de vazamento via URL/logs/referer).

### Logs em tempo real

Logs do pipeline são escritos no Redis (`pipeline_logs:{session_id}`, lista, TTL 24h) via `_log()` em `tasks.py`. O endpoint `/sessions/{id}/status` lê essa lista e retorna o array `logs` para o frontend exibir no painel de terminal em tempo real.

### Auth e auditoria

- JWT (HS256) emitido por `/api/auth/login`, validado pela dep `CurrentUserDep` (`app/core/security.py`). Sem refresh token.
- `AuditLogMiddleware` (`app/core/audit.py`) grava na tabela `audit_log` só as **ações do operador** listadas em `_ACOES` (login, iniciar/parar processamento, gerar/salvar/apagar relatório, PDF, export, Gerador etc.), com rótulo legível em pt-BR. Polling (`/tracker`, `/status`), listagens e prévias **não** entram — rota nova que mereça auditoria precisa ser adicionada em `_ACOES`. Ficha/sessão vêm do caminho (`/sessions/{id}/…` → ficha do `SessionRecord`), da query `?ficha=` ou do endpoint via `anotar(request, ficha=…, …)` quando estão no corpo; outros campos de `anotar` vão para os detalhes (payload). Login recusado fica registrado com o e-mail digitado. IP: `X-Real-IP` (Nginx) ou o da conexão. Não aborta em token inválido — a enforcement é por rota.

### Frontend (`frontend/src/pages/Dashboard.tsx`)

`/dashboard` sem `?sessionId` renderiza a **fila de processamentos** (`components/ProcessingQueue.tsx`): o formulário nunca trava, cada início entra na fila (ids salvos em `localStorage` `velox:fila:{userId}`) e a lista é atualizada por um único polling em lote (`GET /api/sessions/tracker`, 2,5s). Com `?sessionId=X` renderiza o detalhe/revisão daquele atendimento (`SessionDetail`).

Fluxo do operador:

1. Preenche URL da sessão + ficha
2. Seleciona opções: transcrever áudios / enviar imagens / gerar resumo com IA
3. Clica **Iniciar Processamento** → `POST /api/sessions/start` — o item entra na fila e o formulário é liberado para a próxima ficha
4. Clica **Detalhes/Revisar** no item da fila → `/dashboard?sessionId=X`, que faz polling `GET /api/sessions/{id}/status` a cada 2s e exibe logs em tempo real
5. Botão **Parar** disponível durante processamento → `POST /api/sessions/{id}/cancel`
6. Quando `COMPLETED`, aparecem:
   - **Resumir Relatório** (se sem resumo) → `POST /api/sessions/{id}/summarize`
   - **Limpar Resumo** (se com resumo) → `DELETE /api/sessions/{id}/summary`
   - **Exportar Relatório** → `GET /api/sessions/{id}/export` (download `.txt`)
   - **Enviar Novas Imagens** → `POST /api/sessions/{id}/sync-images`
   - **Debug JSON** → `GET /api/sessions/{id}/debug-messages` (download `.json`)
7. Com resumo: **Quadro de Revisão** com editor de texto e três ações:
   - **Salvar Rascunho** → `PUT /api/sessions/{id}/summary` — persiste edições no banco antes de qualquer envio
   - **Baixar PDF** / **Baixar PDF Público** → `GET /api/sessions/{id}/report-html?download=true[&public_only=true]` — PDF gerado no servidor, já nomeado com o número da ficha (o diálogo "Microsoft Print to PDF" ignora o `<title>`, por isso não dependemos da impressão do browser)
   - **Visualizar** → abre a página HTML em nova aba (botões Baixar PDF / Imprimir)
   - **Inserir MGM (Center)** → `POST /api/center/mgm` — **escondido no front** (`SHOW_CENTER_INSERT = false` em `Dashboard.tsx`); a opção "Inserir no Center" também foi removida do formulário

### Gerador de Relatórios (`/gerador-relatorios`)

Incorporado do antigo sistema separado "gerador de relatorios". Não depende de sessão Helena nem persiste nada: o documento é montado na hora com o que vem da tela.

Fluxo (3 etapas em `frontend/src/pages/ReportGenerator.tsx`):
1. Escolhe o **modelo** e informa o **número da ficha** → ao sair do campo, `GET /api/gerador/ficha` completa (só campos vazios) o que o Center tem (`ModeloRelatorio.campos_center`: placa, modelo, cidade/UF, coordenadas, hora do acionamento). Depois cola o texto da 1ª página → `POST /api/gerador/analisar` (parser por rótulos "Rótulo: valor"; o texto prevalece sobre o Center) → campos editáveis por seção. Motorista, transportadora, carga, iscas etc. só existem no texto colado; o `cliente` do Center é a contratante da Velox, não o cliente do relatório
2. Número da ficha → `POST /api/gerador/resumo`: busca as ocorrências no Center (`get_existing_occurrences`, mesmo `CENTER_IDENTIFICADOR_OCORRENCIAS`), descarta automáticas/"inclusão de ficha"/"avanço de situação" e a IA (Agno, `app/agents/gerador_agent.py`) escreve a descrição em texto corrido, revisável
3. Ao abrir a etapa, as fotos da **pasta da ficha no Drive** carregam sozinhas (`GET /api/gerador/drive/fotos`, `services/gerador/drive_fotos.py`), em ordem cronológica e todas marcadas; o operador desmarca, reordena, legenda e pode enviar outras do computador. A pasta vem do `drive_folder_url` do atendimento mais recente da ficha ou, sem ele, da pasta com o nome da ficha no Drive. Prévias via `GET /api/gerador/drive/fotos/{id}?ficha=` — só servem arquivos listados na pasta daquela ficha (lista no Redis `gerador:drive:{ficha}`, 1h), pois a conta do Drive enxerga muito mais. Geração → `POST /api/gerador/documento` (multipart: `itens` em JSON na ordem do documento — `{origem: drive, id}` ou `{origem: upload}` — + `fotos[]` dos uploads); o servidor baixa as do Drive em paralelo → **DOCX** (python-docx; não há mais saída PDF nem LibreOffice). Nome do arquivo: `{placa ou ficha} - {modelo} DD_MM_AAAA.docx` via `Content-Disposition` (exposto no CORS)

**Modelos** ficam em `app/services/gerador/modelos.py` (`ModeloRelatorio` registrado em `MODELOS`): BRK, Buonny e Opentech. Cada um define seções e campos (com sinônimos de rótulo para o parser), instruções da IA, campos de contexto da IA e o `layout` do DOCX. Um cliente novo com a mesma diagramação de um existente só precisa ser definido e registrado — parser, IA, DOCX e a tela (`GET /api/gerador/modelos`) se adaptam; diagramação nova pede um layout em `services/gerador/documento.py`.

Layouts do DOCX (`documento.py`, um gerador por `layout`):
- **`brk`** — montado do zero: logo no cabeçalho e rodapé desenhados pelo código (margens, Arial/Calibri, fotos em pares 7,75cm, legenda em fundo #262626).
- **`buonny` / `opentech`** — partem do **papel timbrado** (`papel_timbrado`, em `app/templates/gerador/`): o relatório oficial do cliente com o corpo esvaziado, mantendo cabeçalho, rodapé, margens, estilos e tema byte a byte (faixa rosa + logo Buonny / folha timbrada Opentech de página inteira). O código só escreve o corpo, com as medidas mapeadas do original (comentadas no arquivo). Buonny: fotos em pares numa tabela de 17,26cm, legenda "Anexos 1 e 2 – ...". Opentech: uma tabela por página, foto única ou par (uma por linha) + "Fotografia 01:" / "Fotografia 02 e 03:" | legenda; com quantidade ímpar a primeira foto vai sozinha.
- As fotos entram na proporção original, contidas na moldura (os originais esticavam). Rotação EXIF, DPI zerado e WEBP são normalizados em `_preparar_imagem`.
- Para trocar o papel timbrado (cliente mudou a identidade visual): pegar um relatório oficial novo, apagar todo o corpo no Word e salvar por cima do `papel_*.docx`. Mexer nas medidas do corpo com cuidado e conferir no Word.

### Frontend — Página de Tarefas Pendentes (`frontend/src/pages/PendingTasks.tsx`)

Nova página em `/tarefas-pendentes`:
- Tabela com todas as `ScheduledSync` de status `PENDING`
- Colunas: Ficha, ID do Chat (truncado), Contato, Agendado Para, **Contagem Regressiva** (atualiza a cada 1s), Status, Ação
- Botão **Cancelar** chama `DELETE /api/sessions/scheduled-syncs/{id}`
- Menu lateral exibe badge vermelho com a contagem em tempo real (polling a cada 30s)

### Frontend — Página de Histórico de Fichas (`frontend/src/pages/History.tsx`)

Página em `/fichas`:
- Lista paginada de todas as `SessionRecord` (consome `GET /api/sessions`)
- Filtros por `ficha` e `status`; mostra operador, contato, se há resumo (`hasSummary`) e raw_content (`hasRawContent`)
- Ponto de entrada para reabrir/revisar atendimentos anteriores

### Rotas do frontend (`App.tsx`)

| Rota | Página | Acesso |
|---|---|---|
| `/login` | `Login` | Público |
| `/dashboard` | `Dashboard` | Autenticado |
| `/tarefas-pendentes` | `PendingTasks` | Autenticado |
| `/fichas` | `History` | Autenticado |
| `/relatorio-ficha` | `FichaReport` | Autenticado |
| `/gerador-relatorios` | `ReportGenerator` | Autenticado |
| `/auditoria` | `Audit` | ADMIN (redireciona para `/dashboard` se não-admin) |

A URL base da API vem de `VITE_API_URL` (inclui o prefixo `/api`). Sem proxy Vite; CORS configurado via `ALLOWED_ORIGINS` no backend.

---

## Banco de Dados

### Tabelas existentes

| Tabela | Modelo | Descrição |
|---|---|---|
| `user` | `User` | Operadores do sistema |
| `session` | `SessionRecord` | Registro de cada pipeline executado |
| `media_file` | `MediaFile` | Imagens/áudios processados por sessão |
| `summary` | `Summary` | Resumo original e editado por sessão |
| `scheduled_sync` | `ScheduledSync` | Tarefas de re-checagem automática agendadas |
| `audit_log` | `AuditLog` | Log de todas as requests auditáveis |

### `SessionRecord` — campos relevantes
- `session_id` (unique): ID da sessão Helena (extraído da URL)
- `raw_content` (Text): timeline completa persistida (fallback quando o Redis expira)
- `session_url`: URL original da sessão Helena
- `drive_folder_url`: link público da pasta da ficha no Drive
- `contact_name`: nome do prestador/contato
- `center_inserted` / `center_duplicate`: estado da inserção no Center
- `error_message`: motivo da falha em syncs/pipeline

> Colunas adicionadas após a criação inicial das tabelas (`drive_folder_url`, `center_inserted`, `center_duplicate`, `error_message`, e `contact_name`/`error_message` em `scheduled_sync`) são aplicadas via migrações incrementais no `lifespan` de `main.py`.

### `ScheduledSync` — campos relevantes
- `task_id` (unique): ID Celery usado para `revoke()` no cancelamento
- `run_at`: datetime UTC de execução agendada
- `contact_name`: extraído do primeiro `FROM_HUB` com campo `senderName`/`contactName`/`contact.name`/`sender.name`; `null` se não encontrado

---

## Convenções a preservar

- **Sem mock de fallback no velox.py** — erros da Helena API aparecem nos logs diretamente.
- **Google Drive mock** — se sem credenciais, retorna IDs falsos sem quebrar o pipeline. Preservar.
- **Center API mock** — se `CENTER_API_KEY` não configurada, retorna sucesso simulado.
- **Transcriber mock** — se `OPENAI_API_KEY` não configurada, retorna texto stub.
- **`markdown=False`** nos agentes Agno — obrigatório para não quebrar o contrato de texto puro do relatório.
- **Imports lazy** em `llm_factory.py` — não importar todos os providers no topo; só o provider ativo é carregado.
- **Todos os logs e strings de UI em português.**
- **Estilo de dependências** do FastAPI: `Annotated` (`CurrentUserDep`, `DbSessionDep`).
- **raw_content** — armazenado em **dois lugares**: Redis com TTL de 7 dias (`_CONTENT_TTL`, acesso rápido) **e** na coluna `session.raw_content` (permanente). Reconstruído a cada re-execução do pipeline. O agente consome esse conteúdo para gerar o relatório; `summarize_session` usa o Redis e cai para a coluna do banco quando o TTL expira.
- **ScheduledSync** — só é criado quando `do_upload_images=True`. Não criar se o usuário desativou upload.
- **`/api/sessions/{id}/report-html`** usa `CurrentUserDep` (cookie httpOnly) — a página é aberta em nova aba via `window.open` e o browser envia o cookie automaticamente. Não voltar a passar o JWT em `?token=` (vetor de vazamento via URL/logs/referer).

### Segurança (preservar)

- **Auth via cookie httpOnly (browser) + token no corpo (uso externo)** — `/api/auth/login` define o cookie `httponly`/`samesite=lax`/`secure` (`COOKIE_SECURE`) E devolve `access_token` no corpo para clientes/integrações fora do browser. O frontend usa exclusivamente o cookie e **nunca** guarda o token no localStorage.
- **`AuthGateMiddleware` (main.py)** — porta de entrada para `/api`: sem token JWT válido, devolve **`401` uniforme** independentemente de a rota existir ou do método HTTP. Impede que `405`/`404` vazem a existência de endpoints para quem não tem token. O token é lido do cookie `access_token` **ou** do header `Authorization: Bearer` (uso externo). Rotas públicas: `/api/auth/login`, `/api/auth/logout` e preflight `OPTIONS`. Registrado "dentro" de CORS/Security para que o 401 carregue os headers necessários. Não remover — os `Depends` por rota continuam como defesa em profundidade (validação de usuário no banco + roles).
- **Docs desligadas por padrão** — `/docs`, `/redoc` e `/openapi.json` só existem quando `ENABLE_DOCS=true`. Mantém a superfície da API oculta de quem não tem token. Habilitar apenas em dev.
- **`/api/audit` é ADMIN-only** — usa `require_role(["ADMIN"])`. Não relaxar para OPERATOR (expõe IPs e ações de todos).
- **Headers de segurança** — `SecurityHeadersMiddleware` em `main.py` aplica `X-Frame-Options`, `X-Content-Type-Options`, `Referrer-Policy` e `Cache-Control` a todas as respostas.
- **PDF do relatório (WeasyPrint)** — `_render_report_pdf` em `sessions.py`; a imagem instala `libpango`/`libharfbuzz-subset0` e `fonts-lato` (fonte offline). O template `report.html` precisa funcionar no Chrome (tela) **e** no WeasyPrint: evitar `grid-column: 1 / -1` (use `span 2`) e testar os dois ao mexer no layout.
- **Escaping no `report-html`** — todo valor dinâmico passa por `html.escape()` (`_fill_template`, summary, drive_url). Nunca interpolar input do usuário sem escapar.

---

## Documentação adicional

- Referência técnica do backend: [`backend/BACKEND.md`](backend/BACKEND.md)
- Referência técnica do frontend: [`frontend/FRONTEND.md`](frontend/FRONTEND.md)
