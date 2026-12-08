# PRD — Organização das pastas do Google Drive por mês

**Status:** Rascunho para discussão
**Autor:** Equipe Velox
**Data:** 16/07/2026
**Contexto de código:** `backend/app/services/gdrive.py`, `backend/app/services/tasks.py`

---

## 1. Problema

Hoje toda ficha vira uma pasta criada **direto** sob a pasta mãe `Velox - Fichas`
(`GOOGLE_DRIVE_ROOT_FOLDER_ID`). A função `find_or_create_folder(ficha)`
(`gdrive.py:78`) sempre usa `root_id` como único `parent`.

Consequências:

- A raiz vira uma **lista plana** de centenas/milhares de pastas de ficha, sem
  nenhum critério de agrupamento — difícil de navegar e auditar.
- Não há um recorte natural (mês) para operações de manutenção, em especial a
  **automação futura de compactar (zipar) e arquivar** pastas antigas para
  economizar espaço no Drive.

## 2. Objetivo

Introduzir um nível intermediário de organização: **pastas de mês** entre a raiz
e as pastas de ficha.

```
Velox - Fichas/                    (raiz — GOOGLE_DRIVE_ROOT_FOLDER_ID)
├── Julho - 07 - 2026/             (pasta de mês — NOVO)
│   ├── 12345/                     (pasta da ficha)
│   ├── 12346/
│   └── ...
├── Agosto - 08 - 2026/
│   ├── 12400/
│   └── ...
└── ...
```

Isso destrava, num passo futuro, uma automação que compacta a pasta de um mês
inteiro (ex: `Julho - 07 - 2026`) num `.zip` quando o mês fecha.

### Não-objetivos (fora do escopo desta entrega)

- **Migração das pastas de ficha já existentes** na raiz — será tratada depois,
  em iniciativa separada. Esta entrega vale para **fichas novas**; pastas antigas
  permanecem onde estão.
- **A automação de zipar/arquivar** propriamente dita — este PRD apenas prepara a
  estrutura de pastas que a viabiliza.

## 3. Decisões tomadas

| Decisão | Escolha |
|---|---|
| **Qual data define o mês** | A **data do atendimento** — `createdAt` da 1ª mensagem da timeline (a data em que o socorro aconteceu), **não** a data em que o pipeline rodou. |
| **Migração de pastas antigas** | Adiada. Foco é a funcionalidade nova para fichas novas. |
| **Nomenclatura da pasta de mês** | `Mês - NN - AAAA` com espaços ao redor do `-`, ex: `Julho - 07 - 2026`. |
| **Fuso canônico** | `America/Sao_Paulo` para o cálculo do mês. |
| **Flag liga/desliga** | Não haverá flag. Agrupamento por mês é **comportamento padrão fixo** (evita estado híbrido no Drive; modo mock já cobre o cenário sem credenciais em dev). |
| **Visibilidade das pastas** | Pasta de **mês** e pasta de **ficha** ambas **públicas** ("anyone with link = reader"), mesma regra de hoje. |

### 3.1 Por que "data do atendimento"

Um atendimento iniciado em 31/07 mas processado em 01/08 deve pertencer a
**julho** — é quando o socorro ocorreu. Isso mantém coerência histórica e garante
que, quando julho for zipado, todas as fichas de julho estejam lá dentro.

## 4. Requisitos funcionais

### RF-1 — Derivar o mês a partir da data do atendimento

- A data de referência é o `createdAt` da **primeira mensagem** da timeline
  (mensagens já são ordenadas por `createdAt` no pipeline).
- Converter para o fuso canônico **`America/Sao_Paulo`** antes de extrair mês/ano
  (mesmo fuso já usado em `tasks.py:120`).
- Fallback: se não houver `createdAt` válido na primeira mensagem, usar a data de
  processamento (mês atual) e registrar aviso no log.

### RF-2 — Nome da pasta de mês

- Formato: `{NomeMês} - {NN} - {AAAA}` → `Julho - 07 - 2026`.
- Nome do mês em pt-BR, capitalizado. Mapa fixo de 1→"Janeiro" … 12→"Dezembro"
  (não depender de locale do sistema, que não é garantido no container).

### RF-3 — Criar/reutilizar a hierarquia de pastas

- `find_or_create_folder` passa a aceitar um **parent** configurável (hoje é
  sempre `root_id`).
- Fluxo de resolução:
  1. Resolver/criar a pasta de mês **sob a raiz** (`parent = root_id`).
  2. Resolver/criar a pasta da ficha **sob a pasta de mês**
     (`parent = <id da pasta de mês>`).
- Ambas as buscas continuam por `name + parent + trashed=false`, garantindo
  **idempotência**: re-processar a mesma ficha, ou o auto-sync (`sync_session_images`),
  resolve exatamente a mesma pasta.

### RF-4 — Visibilidade das pastas (ambas públicas)

- Tanto a **pasta de mês** quanto a **pasta da ficha** recebem `_make_public`
  ("anyone with link = reader"), mantendo a mesma regra aplicada hoje às pastas de
  ficha.
- Decisão consciente: aceita-se que o link de um mês exponha as fichas daquele mês
  — sem impacto para o negócio neste contexto.

### RF-5 — `drive_folder_url`

- Continua apontando para a **pasta da ficha** (agora aninhada no mês). Nenhuma
  mudança para o consumidor do link (Center, report-html, frontend).

## 5. Requisitos não-funcionais

- **Idempotência total:** múltiplas execuções nunca duplicam pastas de mês nem de
  ficha. A janela crítica é a criação concorrente da mesma pasta de mês por dois
  atendimentos simultâneos — ver Riscos.
- **Compatibilidade com Drive Compartilhado:** preservar `supportsAllDrives` /
  `includeItemsFromAllDrives` / `corpora="allDrives"` nas novas buscas.
- **Modo mock preservado:** sem credenciais, retornar IDs falsos sem quebrar o
  pipeline (incluindo a pasta de mês fake).
- **Custo de API:** +1~2 chamadas de `list`/`create` por ficha (resolução da
  pasta de mês). Aceitável; pode ser mitigado com cache em memória por
  `(mês, parent)` dentro de uma execução.

## 6. Esboço de implementação

> Não é código final — só direção para dimensionar o esforço.

**`gdrive.py`** — generalizar a função de pasta:

```python
def find_or_create_folder(folder_name: str, parent_id: str | None = None) -> str:
    parent = parent_id or settings.GOOGLE_DRIVE_ROOT_FOLDER_ID
    # busca por name + parent (igual hoje, trocando root_id por parent)
    # cria com "parents": [parent] se não existir
    # _make_public no id resultante (ambas as pastas são públicas)
```

**`tasks.py`** — em `_upload_images_from_messages` (linha ~84), antes de resolver
a pasta da ficha:

```python
month_name = _month_folder_name(data_do_atendimento)      # "Julho - 07 - 2026"
month_id   = find_or_create_folder(month_name)             # sob a raiz
folder_id  = find_or_create_folder(ficha, parent_id=month_id)  # sob o mês
```

`_month_folder_name` usa o mapa pt-BR de meses + o fuso canônico definido no RF-1.

A **data do atendimento** deve ser derivada da lista `messages` já disponível na
função (primeira mensagem com `createdAt`).

## 7. Riscos e pontos de atenção

| Risco | Mitigação |
|---|---|
| **Corrida na criação da pasta de mês** (2 atendimentos do mesmo mês em paralelo criam 2 pastas homônimas) | Após `create`, re-listar por nome e adotar a mais antiga; ou serializar via lock. Avaliar se o volume justifica. |
| **Virada de meia-noite** na fronteira do mês | Resolvido: fuso canônico único `America/Sao_Paulo` fixado no RF-1. |
| **Ficha que aparece em 2 meses** (raro — auto-sync 3h depois pode ter mensagens do mês seguinte) | A pasta é fixada pela data da **1ª** mensagem; o auto-sync deve reusar o mesmo mês, não recomputar. Garantir determinismo. |
| **Locale no container** para nome do mês | Não usar `strftime("%B")`; usar mapa fixo pt-BR. |
| **Pastas antigas na raiz** convivendo com as novas de mês | Aceito nesta fase (migração adiada). Raiz terá pastas de ficha + pastas de mês misturadas até a migração. |

## 8. Fundação para a automação futura de zip

Com as fichas agrupadas por mês, a automação de arquivamento poderá:

1. Identificar meses **fechados** (ex: rodar todo dia 5 para o mês anterior).
2. Baixar/compactar a pasta do mês num `.zip`.
3. Substituir a pasta pelo `.zip` (ou movê-la para uma pasta `Arquivados`).

Fica como **fase 2** — este PRD só entrega a estrutura de pastas por mês.

## 9. Critérios de aceite

- [ ] Uma ficha nova processada gera a pasta `Velox - Fichas / {Mês} - {NN} - {AAAA} / {ficha}`.
- [ ] O mês é derivado da **data do atendimento**, não da data de processamento.
- [ ] Re-processar a mesma ficha (ou rodar o auto-sync) **não** duplica pastas.
- [ ] Duas fichas do mesmo mês compartilham a mesma pasta de mês.
- [ ] `drive_folder_url` aponta para a pasta da ficha aninhada e o link é público.
- [ ] Tanto a pasta de **mês** quanto a de **ficha** ficam públicas ("anyone with link").
- [ ] Modo mock continua funcionando sem credenciais.
- [ ] Nome do mês em pt-BR correto independente do locale do container.

## 10. Questões resolvidas

1. ~~Fuso canônico~~ → **`America/Sao_Paulo`**.
2. ~~Formato do nome~~ → **`Julho - 07 - 2026`** (com espaços ao redor do `-`).
3. ~~Flag liga/desliga~~ → **Sem flag**; comportamento padrão fixo.

Todas as questões em aberto foram decididas. PRD pronto para virar plano de implementação.

## 11. Análise de impacto — regras de negócio entrelaçadas

`find_or_create_folder(ficha)` é chamada num **único ponto** — `_upload_images_from_messages`
(`tasks.py:84`) — mas alcançada por **dois caminhos** que precisam concordar no
mês, senão a mesma ficha vira duas pastas:

```
process_session ──> _locked_upload_images (488) ──┐
                                                  ├──> _upload_images_from_messages (84) ──> find_or_create_folder
sync_session_images ──> _locked_upload_images (619) ──┘
```

### 🔴 R1 — Determinismo `process` × `sync` (maior risco)
- `process_session` **ordena** as mensagens (`messages.sort`, `tasks.py:228`) → `messages[0]` é a mais antiga.
- `_async_sync_images` (`tasks.py:606`) **não reordena** antes do upload. Se o mês for derivado de `messages[0]`, o sync pode escolher outra "primeira" mensagem → **outro mês** → pasta de ficha duplicada.
- **Agravante:** `_upload_images_from_messages` sobrescreve `rec.drive_folder_url` a cada execução (`tasks.py:89`). Mês divergente → URL "pula" de pasta e as imagens já enviadas (dedup por `file_id`) ficam na pasta antiga → **imagens espalhadas em 2 meses + link trocado**.
- **Mitigação:** derivar o mês de `min(createdAt)` de forma determinística (não de `messages[0]`); calcular a data-âncora **uma vez** e, idealmente, persisti-la.

### 🔴 R2 — Fallback não pode usar `datetime.now()`
- Se a 1ª mensagem não tiver `createdAt`, o fallback "data de processamento" diverge: `process` roda ~3h antes do `sync` (`AUTO_SYNC_DELAY_SECONDS`). Na virada de mês, um cai em julho e o outro em agosto.
- **Mitigação:** fallback determinístico — usar um carimbo fixo (ex: `SessionRecord.created_at`), **nunca** `datetime.now()`.

### 🟡 R3 — `drive_folder_url` alimenta o Center
- No `process_session`, a inserção no Center (`tasks.py:426-449`) **lê** `drive_folder_url`; o upload que a **grava** (`tasks.py:89`) roda depois (`tasks.py:488`). Se o mês divergir (R1), o Center pode registrar um link que deixa de ser o oficial. Reforça a necessidade de travar o determinismo.

### 🟡 R4 — Corrida na pasta de mês é entre sessões distintas
- O lock existente `upload_lock:{session_id}` (`tasks.py:190`) é **por sessão** e **não** cobre a pasta de mês, compartilhada entre sessões. Duas fichas do mesmo mês em paralelo podem criar **duas pastas de mês homônimas**.
- **Mitigação:** após `create`, re-listar por nome e adotar a mais antiga; ou lock global `folder_lock:{month_name}`.

### 🟢 R5 — Superfície de falha do Drive dobra (tolerado)
- Agora são 2 chamadas `find_or_create_folder` (mês + ficha). Como `_locked_upload_images` já roda dentro de `try/except` (`tasks.py:487-494`) e a sessão fica `COMPLETED`, uma falha na pasta de mês é tolerada e retentada no sync. Sem regressão.

### 🟢 R6 — Compatíveis, sem ação
- `debug_gdrive.py:63` chama `find_or_create_folder(name)` — `parent_id` opcional mantém a assinatura.
- **Mock:** as 2 chamadas retornam IDs falsos; `folder_url` continua válido.
- **Dedup `MediaFile`** por `file_id` independe da pasta — desde que o mês não drifte (R1).

### Conclusão
Os riscos R1 e R2 têm a **mesma raiz**: o mês precisa ser uma função **determinística e estável** do atendimento, calculada uma vez e idêntica em qualquer reexecução. Recomenda-se: (a) âncora = `min(createdAt)` das mensagens (com sort garantido nos dois caminhos), (b) fallback fixo por `SessionRecord.created_at`, (c) opcionalmente persistir o mês/âncora resolvido para blindar contra qualquer recomputação futura.
