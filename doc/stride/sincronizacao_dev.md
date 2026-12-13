# STRIDE no frontend: plano de implementação

> **Estado: definitivo (2026-12-07).** Está pronto para implementar passo a passo. Cada passo diz os ficheiros, o que fazer e quando está pronto.
> Repositórios:
> - `RepoPrint-Backend`, branch `stride-implementation` (já tem a `dev`: merges `e85dbcf` e `e79a2d7`, este com as PRs #21 e #24);
> - `RepoPrint-Frontend`, branch `STRIDE_front`.

## 0. Resumo

O motor STRIDE passa do backend (Python) para o navegador (TypeScript), como já aconteceu com o LINDDUN. Analisa o mesmo DFD que o LINDDUN: a configuração e o código combinados. O backend fica só com os **falsos positivos de cada utilizador**. O motor Python mantém-se até o frontend deixar de o usar e só então sai.

Há três entregas:

| Entrega | Repositório | O quê | Depende de |
|---|---|---|---|
| **PR-B1** | Backend | Tabela, rotas e testes dos falsos positivos STRIDE | nada |
| **PR-F** | Frontend | Motor STRIDE em TypeScript, `useStride`, falsos positivos, interface | a PR-B1, só para o passo F6 de ponta a ponta |
| **PR-B2** | Backend | Retirar o motor Python e as rotas `/stride` e `/stride/analyze` | a PR-F integrada |

**Já feito:** os relatórios de referência que servem de prova de que o port está certo (secção 3).

---

## 1. Contexto: o que a `dev` mudou e porque é que o STRIDE tem de mudar

- **DFD.**
  - O `/dfd` passou a analisar repositórios privados, com o token da GitHub App (`resolve_private_token`) e uma cache só para privados.
  - O endpoint novo `GET /dfd/source` devolve os ficheiros de configuração. Com eles, o navegador constrói o **overview**.
  - O DFD que a aplicação mostra é **combinado no navegador** (`src/lib/dfd/combine.ts`): overview mais o código.
  - O backend sozinho só vê o código. Os serviços e as bases de dados do compose só existem no grafo combinado.
- **Histórico** (MongoDB, cifrado, `app/services/history/`): cada registo guarda o DFD (`{overview, detail, partial}`) e as estatísticas do Git. As ameaças não se guardam; voltam a ser calculadas a partir do DFD guardado.
- **LINDDUN** (PR #22 no backend, branch `linddun-serverless` no frontend):
  - o motor passou para o frontend (`src/linddun/engine/`);
  - o backend só guarda falsos positivos (`app/linddun/`, tabela `linddun_false_positives`).
- **GitHub App:** tabela `github_installations` e `app/services/github_app.py`.
- **A API responde em português.** O router STRIDE é a exceção: está em inglês.

### Como o LINDDUN corre no navegador (o modelo a seguir)
1. `loadDfd(repo, code)` (`src/linddun/dfd.ts`):
   - vai buscar o overview com `getOverview`, que usa o `/dfd/source` e guarda em cache no `localStorage`;
   - com `code: true`, junta-lhe o detail (`getDetail` → `GET /dfd`) com `combineGraphs`;
   - se o detail falhar, fica só com o overview, e o relatório diz `scope: "configuration"`.
2. `analyzable(graph)` tira testes, docs e exemplos (`withoutAuxiliary`).
3. `analyzeLinddun(graph)` corre o motor e devolve o relatório. Nada vai ao servidor.
4. `useLinddun(repo, { code })` é usado no dashboard e no instant analyzer. `useLinddun(repo, { graph })` é usado no canvas, incluindo as análises abertas do histórico (recalcula, commit `cc05bae`).
5. Falsos positivos:
   - `src/linddun/false-positives/` → `/api/backend/linddun/false-positives`, pelo proxy com a sessão;
   - a chave de uma ameaça é `threat_id|component_id`;
   - na interface, as ameaças marcadas saem da lista e do diagrama e vão para um bloco recolhido "Marked as false positive (n)", com *undo*.

---

## 2. Decisões

| # | Decisão |
|---|---|
| D1 | O motor STRIDE vai para o frontend, em `src/stride/`, com a mesma estrutura de `src/linddun/` |
| D2 | O STRIDE analisa o mesmo grafo que o LINDDUN: `analyzable(combineGraphs(overview, detail))`. Se o detail falhar, analisa só o overview (`scope: "configuration"`) |
| D3 | Tabela `stride_false_positives` igual à `linddun_false_positives` |
| D4 | As tabelas antigas (`threat_findings`, `false_positive_feedbacks`, `analysis_runs`, `dfd_graphs`) ficam como estão |
| D5 | As mensagens novas da API são em português. A interface do frontend continua em inglês |
| D6 | No frontend parte-se do **merge de `origin/linddun-serverless` em `STRIDE_front`** |
| D7 | O port usa **as mesmas regras e o mesmo cálculo**: catálogo, IDs `STRIDE-X-NN`, matriz OWASP e exposição. O relatório passa a ter o formato do LINDDUN (secção 4, F3) |
| D8 | O motor Python só sai na PR-B2, depois de a PR-F estar integrada |
| D9 | **O histórico não muda.** O STRIDE volta a ser calculado a partir do DFD guardado, como o LINDDUN |
| D10 | O motor TS mantém **o seu próprio filtro de auxiliares** (`isAuxiliaryOrTest`, port direto). O `useStride` aplica `analyzable()` antes, como o LINDDUN. Os dois filtros juntos não fazem mal, e manter o do motor garante a equivalência com o Python |
| D11 | **Evidências** de cada ameaça vêm do `provenance.evidence` do nó ou da ligação (`{file, line, note}`), sem repetições. Nas regras que dependem de rotas juntam-se também as rotas (`{method} {path}`, com `file`/`line`) |
| D12 | **Falsos positivos na interface: igual ao LINDDUN.** Saem da lista, do resumo e do diagrama e ficam num bloco recolhido com *undo* |
| D13 | A normalização do URL do repositório passa para `app/services/github.py::canonical_repo_url` e é usada pelos dois routers. É uma mudança pequena em `app/linddun/router.py`; avisar quem a escreveu |
| D14 | Rotas novas: `/stride/false-positives`. O router antigo (`/stride`, `/stride/analyze`) convive com elas até à PR-B2 |

---

## 3. Prova de equivalência (já feito)

**O que existe agora no backend:**

| Ficheiro | O quê |
|---|---|
| `tests/fixtures/stride_golden/voting-combined.input.json` | `analyzable(combineGraphs(buildOverview(voting-files), voting-detail))`: o caso normal. 15 nós, 14 ligações |
| `tests/fixtures/stride_golden/voting-overview.input.json` | `analyzable(buildOverview(voting-files))`: só a configuração. 7 nós, 7 ligações |
| `tests/fixtures/stride_golden/flask-detail.input.json` | O `GET /dfd` real do `pallets/flask`, sem filtro: põe à prova o filtro de auxiliares do motor. 37 nós, 48 ligações |
| `tests/fixtures/stride_golden/*.expected.json` | O que o motor Python responde (opções por omissão): 108, 74 e 114 findings |
| `scripts/export_stride_golden.py` | Volta a gerar os `*.expected.json` (`uv run python scripts/export_stride_golden.py [pasta]`) |
| `tests/test_stride_golden.py` | Garante que os ficheiros continuam iguais ao que o motor Python dá |

- Os `*.input.json` foram exportados com o **código real do frontend** (`linddun-serverless`), a partir dos fixtures de `src/lib/dfd/__fixtures__/`. Usou-se uma worktree temporária, já apagada, e a `STRIDE_front` não foi tocada.
- **Cobertura:** disparam 24 das 28 regras. As 4 que faltam (`E-06`, `I-03`, `T-05`, `T-07`) estão nos testes unitários Python, que também passam para TS (F4).
- **Chave única:** o par `(threat_id, component_id)` nunca se repete em nenhum relatório, por isso serve de chave aos falsos positivos.
- **Exposição:** com grafos reais só aparece `High`/`Low`. O caso `Medium` está coberto pelos testes unitários.

**Critério de "port correto"** (teste do frontend, passo F4). Para cada caso, `analyzeStride(input)` tem de dar, **pela mesma ordem**, findings com os mesmos valores nos campos:
- `threat_id`, `component_id`, `component_name`, `category`, `stride_letter`;
- `severity`, `base_severity`, `exposure_level`, `risk_rationale`;
- `target_type`, `finding_type`, `confidence`;
- `title`, `description`, `mitigation`, `references`;
- `source`, `target`, `protocol`, `file_path`.

Têm também de bater o `stride_matrix` e as contagens por categoria, severidade, tipo e confiança. Os campos novos (`node_ids`, `evidence`, `analyzed_at`...) ficam de fora da comparação.

---

## 4. Plano

### PR-B1: falsos positivos STRIDE (backend, `stride-implementation`)

**B1.1 Helper partilhado** (`refactor(github): share repository url normalization`)
- Criar `canonical_repo_url(repository: str) -> str` em `app/services/github.py`:
  - aceita `owner/repo` ou um URL;
  - devolve `https://github.com/owner/repo` em minúsculas;
  - um URL inválido levanta `GitHubError`.
- Em `app/linddun/router.py`, `_repository_url` passa a usar o helper (mantém o `HTTPException` com o status do erro).
- Testes do helper em `tests/test_github*.py`.
- **Pronto quando:** `tests/linddun/test_false_positives.py` passa sem alterações.

**B1.2 Modelo e migração** (`feat(stride): store false positives per user`)
- `app/stride/__init__.py` (vazio) e `app/stride/models.py`:
  - `StrideFalsePositive(IdMixin, CreatedAtMixin, Base)`, `__tablename__ = "stride_false_positives"`;
  - colunas iguais às de `LinddunFalsePositive`;
  - `UniqueConstraint("user_id", "repository", "threat_id", "component_id", name="uq_stride_false_positives_user_threat")`.
- `app/models/__init__.py`: importar e exportar `StrideFalsePositive`.
- `alembic/versions/20261207_<rev>_stride_false_positives.py`:
  - `down_revision = "b8d0f2a4c6e1"`: a junção de heads da `dev` (PR #24). Começou em `d26f4b08e17c`; no merge `e79a2d7` passou para depois da junção, para o histórico ter um só head. Uma base de dados que já tinha a `c813ecd54464` com o pai antigo tem de fazer primeiro `alembic downgrade d26f4b08e17c` (ou ser criada de novo);
  - cria a tabela, a FK `users.id ON DELETE CASCADE`, os índices `ix_..._threat_id` e `ix_..._user_id` e a chave única, tudo numa migração;
  - `downgrade` faz o inverso.
- `tests/test_database_migrations.py`: acrescentar `stride_false_positives` onde está `linddun_false_positives`.

**B1.3 Schemas e router** (`feat(stride): false positive endpoints`)
- `app/stride/schemas.py`:
  - `StrideEvidence`: `detail` (≤1000), `file` (≤1000), `line`.
  - `StrideThreat`:
    - `threat_id: str = Field(pattern=r"^STRIDE-[STRIDE]-\d{2}$")`;
    - `component_id` (1..1000), `component_name`, `file_path`, `source`, `target` (≤1000);
    - `category: Literal[6 categorias]`;
    - `evidence: list[StrideEvidence]` (≤500).
  - `StrideFalsePositiveIn`: `repository` (1..500), `threat: StrideThreat`, `reason` (≤2000).
  - `StrideFalsePositiveOut`: `id`, `threat_id`, `component_id`, `reason` (`from_attributes`).
- `app/stride/router.py`: `APIRouter(prefix="/stride/false-positives", tags=["stride"])`, cópia do router LINDDUN com `canonical_repo_url`:
  - `GET ?repository=`: os do utilizador nesse repositório, por `created_at`;
  - `POST`: *upsert* (`on_conflict_do_update`), 201, auditoria `stride.false_positive_marked`;
  - `DELETE /{id}`: 404 `"Falso positivo não encontrado"` se não existir ou for de outro utilizador; auditoria `stride.false_positive_removed`; 204.
- `main.py`: `include_router(stride_false_positives_router)` antes do router antigo `stride.router`.
- **Pronto quando:** `GET /stride?url=...` e `POST /stride/analyze` continuam a funcionar (os testes de `tests/test_stride_router.py` passam).

**B1.4 Conta** (`feat(account): include stride false positives in data export`)
- `app/services/account.py`: `"stride_false_positives": await rows(session, StrideFalsePositive, StrideFalsePositive.user_id == user.id)`.
- Apagar a conta: o `CASCADE` trata disso. Juntar uma verificação ao teste que já apaga a conta.

**B1.5 Testes** (`tests/stride/__init__.py`, `tests/stride/test_false_positives.py`, a partir de `tests/linddun/test_false_positives.py`)
- Marcar devolve 201 e o `id`.
- Marcar outra vez a mesma ameaça devolve o mesmo `id` e atualiza o motivo.
- Listar só devolve os do utilizador e do repositório. `owner/repo`, `https://github.com/Owner/Repo.git` e `.../repo/` são o mesmo repositório.
- Apagar o de outro utilizador dá 404.
- `threat_id` inválido (`L1`, `STRIDE-X-01`) dá 422.
- Sem sessão dá 401.
- Repositório inválido dá o erro do `GitHubError`.
- A auditoria fica registada.
- O export da conta inclui a tabela.

**B1.6 Documentação** (`docs(stride): ...`)
- Mover `doc/STRIDE_CONTEXTUAL_RISK.md` para `doc/stride/`. **Atenção:** `/doc` está no `.gitignore`. Só entram no git os ficheiros adicionados com `git add -f`, como o LINDDUN fez com `doc/linddun/`. Para partilhar este plano e o documento de risco, usar `git add -f doc/stride/`.
- README: tabela de endpoints com `GET|POST /stride/false-positives` e `DELETE /stride/false-positives/{id}`.

**Pronto quando (PR-B1):** `uv run pytest` passa, incluindo `test_stride_golden.py`. `alembic upgrade head` e `downgrade -1` funcionam numa base de dados local. A CI passa (Mongo, pip-audit, Trivy).

---

### PR-F: motor STRIDE no navegador (frontend, `STRIDE_front`)

**F0. Merge** (`merge: linddun-serverless into STRIDE_front`)
- `git fetch && git merge origin/linddun-serverless`. Há **8 conflitos previstos**:

| Ficheiro | Resolução |
|---|---|
| `src/linddun/index.ts`, `src/linddun/use-linddun.ts` | Fica a versão `linddun-serverless` |
| `src/lib/config.ts`, `src/lib/findings.ts` | Fica a `linddun-serverless`. Da `STRIDE_front` só se mantém o que não for do LINDDUN antigo |
| `src/components/dashboard/dashboard-view.tsx`, `threats-tab.tsx` | Base `linddun-serverless`, mais a secção STRIDE da `STRIDE_front` (que ainda usa `useRepositoryStride`) |
| `src/styles/dashboard-threats.css` | Base `linddun-serverless`, mais as classes STRIDE da `STRIDE_front` |
| `src/components/dashboard/__snapshots__/ui-snapshots.test.tsx.snap` | Gerar de novo (`vitest -u`) depois de resolver o resto |

- Apagar o LINDDUN antigo que vem da `STRIDE_front`: `src/linddun/{client,client.test,mapper,engine,types}.ts`, `src/linddun/catalog.json` e `src/app/api/linddun/route.ts`.
- **Pronto quando:** `npm test`, `npm run lint` e `npm run build` passam. No dashboard aparecem o LINDDUN (no navegador) e o STRIDE (ainda pelo backend).

**F1. Grafo partilhado** (`refactor(dfd): share the analysis graph between engines`)
- Mover `loadDfd` e `analyzable` de `src/linddun/dfd.ts` para `src/lib/dfd/analysis-graph.ts`, mais o `dfd.test.ts`.
- `src/linddun/use-linddun.ts` passa a importar de lá. A cache de *promises* (`pending`) fica partilhada: o STRIDE e o LINDDUN no mesmo ecrã pedem o DFD uma só vez.
- **Pronto quando:** os testes LINDDUN passam sem mudanças de comportamento.

**F2. Fixtures e catálogo** (`test(stride): golden reports from the python engine`)
- Copiar `RepoPrint-Backend/tests/fixtures/stride_golden/*.json` para `src/stride/engine/__fixtures__/`.
- Acrescentar uma linha ao `src/lib/dfd/__fixtures__/README.md` (ou um README novo na pasta) a dizer de onde vêm e como se voltam a gerar.
- Copiar `app/engines/stride/stride_catalog.json` para `src/stride/engine/catalog.json` e juntar `"version": "1.0.0"`, que passa a ser o `catalog_version`.

**F3. Tipos e motor** (`feat(stride): serverless engine`)
- `src/stride/engine/types.ts`:
  ```ts
  export const STRIDE_CATEGORIES = ["Spoofing","Tampering","Repudiation","Information Disclosure","Denial of Service","Elevation of Privilege"] as const;
  export type StrideCategory = (typeof STRIDE_CATEGORIES)[number];
  export type Level = "Critical" | "High" | "Medium" | "Low";            // severidade
  export type Grade = "High" | "Medium" | "Low";                        // exposição e confiança
  export type TargetType = "process" | "data_store" | "data_flow" | "external_entity";
  export type FindingType = "vulnerability" | "architectural_hardening";

  export interface StrideRule { id: string; category: StrideCategory; stride_letter: string; applies_to: TargetType;
    severity: Level; finding_type?: FindingType; default_confidence?: Grade; conditions?: Record<string, unknown>;
    title: string; description: string; mitigation?: string; references?: string[] }

  export interface StrideEvidence { detail: string; file?: string; line?: number }

  export interface StrideThreat {
    threat_id: string; category: StrideCategory; stride_letter: string;
    severity: Level; base_severity: Level; exposure_level: Grade; risk_rationale: string;
    target_type: TargetType; finding_type: FindingType; confidence: Grade;
    component_id: string; component_name: string;
    node_ids: string[];                     // nós onde se mostra (o elemento, ou origem e destino de uma ligação)
    title: string; description: string; mitigation: string; references: string[];
    source: string | null; target: string | null; protocol: string | null; file_path: string | null;
    evidence: StrideEvidence[];
  }

  export interface StrideReport {
    repository: string; analyzed_at: string; catalog_version: string; scope: "code" | "configuration";
    summary: { total_findings: number; by_category: Record<StrideCategory, number>; by_severity: Record<Level, number>;
               by_type: Record<FindingType, number>; by_confidence: Record<Grade, number> };
    threats: StrideThreat[];
    stride_matrix: Record<string, StrideCategory[]>;
    parents: Record<string, string>;
  }
  ```
- `src/stride/engine/engine.ts`: `analyzeStride(graph: DfdGraph, options?: { filterAuxiliary?: boolean; includeRecommendations?: boolean }): StrideReport`. É um **port função a função** de `defensive_stride_engine.py`, com os mesmos nomes em camelCase e o mesmo texto nas `risk_rationale`:

| Python | TypeScript | Notas |
|---|---|---|
| `_RISK_MATRIX` | `RISK_MATRIX` | igual |
| `analyze` | `analyzeStride` | a mesma ordem: primeiro os elementos, depois as ligações, as regras pela ordem do catálogo |
| `_normalize_dfd` | `normalize` | só `nodes/edges`: `kind`→`type`, `label`→`name` |
| `_build_graph_context` | `graphContext` | |
| `_is_auxiliary_or_test`, `_is_flow_connected_to_auxiliary` | `isAuxiliaryOrTest`, `flowTouchesAuxiliary` | D10 |
| `_is_rule_applicable_to_element` / `_flow` | `appliesToElement` / `appliesToFlow` | |
| `_is_flow_duplicate_ingress` | `isDuplicateIngress` | |
| `_extract_properties` | `propertiesOf` | a mesma ordem de fusão: `extra` → `properties` → topo; a mesma inferência de autenticação |
| `_matches_conditions` | `matches` | o mesmo modelo defensivo (`None` com `False` esperado conta como verdadeiro) |
| `_assess_exposure`, `_calculate_contextual_risk` | `exposureOf`, `contextualRisk` | |
| `_create_finding` | `toThreat` | mais `node_ids`, `evidence` (D11) e `component_name` sempre preenchido |

- O `repository` vem de `graph.repository` (`owner/repo`).
- O `scope` é `"code"` se algum nó tiver `provenance.source === "code"`, senão `"configuration"`.
- O `parents` vem dos `parent` dos nós (como no LINDDUN).
- **Cuidados no port:**
  - `dict.get(x, default)` só usa o default quando a chave **não existe**; `??` também troca `null`. Rever caso a caso.
  - Em Python, `str(None)` dá `"None"`; não confiar em coerções.
  - `any`/`all` sobre listas vazias.
  - O `in` sobre strings e sobre listas.
  - A ordem das chaves dos dicts, que o JS mantém para chaves que não são números.

**F4. Testes do motor** (`test(stride): ...`)
- `src/stride/engine/golden.test.ts`: para cada `*.input.json`, compara com o `*.expected.json` segundo o critério da secção 3.
- `src/stride/engine/engine.test.ts`: passar os 35 testes de `tests/test_defensive_stride_engine.py` (incluindo as regras `E-06`, `I-03`, `T-05`, `T-07` e a exposição `Medium`), mais testes dos campos novos: `node_ids` de uma ligação, `evidence` sem repetições, `scope`, `parents`.
- Para grafos pequenos, usar `src/stride/engine/fixture.ts` (como `src/linddun/engine/fixture.ts`) ou reaproveitar esse.
- **Pronto quando:** os testes golden e os unitários passam.

**F5. Hook e conversão para a interface** (`feat(stride): analyse in the browser`)
- `src/stride/use-stride.ts`: `useStride(repository, { code?, graph? }): { status, report, error, refetch }`. É uma cópia de `useLinddun`, com `analyzeStride(analyzable(graph))` e a mesma mensagem de erro adaptada ("The security analysis failed. Please try again.").
- `src/stride/findings.ts`:
  - `threatKey`, `findingId` (prefixo `stride-`);
  - `toFinding`, com o mapeamento de severidade, probabilidade e esforço que hoje está em `src/lib/api/stride.ts` (`mapSeverity`, `mapConfidence`, `mapEffort`);
  - `repositoryStrideFindings(report, falsePositives)`, `attachStrideFindingsToDfdModel`, `refreshStrideFindings`, como os do LINDDUN.
- `src/stride/index.ts`: exporta os tipos, o motor, os findings e o hook.

**F6. Falsos positivos** (`feat(stride): mark threats as false positives`)
- `src/stride/false-positives/api.ts`: cópia da do LINDDUN, com `URL_PATH = "/api/backend/stride/false-positives"`. Envia `threat` só com os campos do `StrideThreat` do backend: `threat_id`, `component_id`, `component_name`, `file_path`, `source`, `target`, `category`, `evidence`.
- `src/stride/false-positives/use-stride-false-positives.ts`: cópia do hook do LINDDUN.
- Modal: tornar `src/linddun/false-positives/false-positive-modal.tsx` genérico. Passa para `src/components/threats/false-positive-modal.tsx` e recebe título e descrição por *props*; o LINDDUN e o STRIDE usam o mesmo.
- Testes: `api.test.ts`, cópia da do LINDDUN.

**F7. Interface** (`feat(threats): stride report from the browser engine`)
- `src/stride/components/stride-results.tsx`: a secção STRIDE, ao estilo de `linddun-results.tsx`:
  - as ativas agrupadas por categoria, com severidade, exposição, `risk_rationale`, mitigação, referências e evidências;
  - o resumo por severidade;
  - o `scope` à vista ("Configuration only" se for o caso);
  - o bloco recolhido "Marked as false positive (n)" com *undo* (D12).
- `threats-tab.tsx`: usa `StrideResults`, e o modal partilhado para marcar.
- `dashboard-view.tsx`: `useStride(isDemo ? "" : repo, { code: true })` e `useStrideFalsePositives(repo)`.
- `canvas-loader.tsx`: `useStride(repo, { graph })`; `canvas-view.tsx` usa `refreshStrideFindings` (como o LINDDUN).
- `instant-analyzer.tsx`: `useStride(repo, { code: true })`.
- Separador DFD: `attachStrideFindingsToDfdModel` para pôr as ameaças no nó visível.
- Apagar `src/lib/api/stride.ts`, `src/lib/api/stride.test.ts` e `src/hooks/use-repository-stride.ts`.
- **Pronto quando:**
  - `npm test`, `npm run lint` e `npm run build` passam;
  - no separador de rede não aparece nenhum pedido a `/stride` nem a `/stride/analyze`. Verificar no dashboard, no canvas, numa análise aberta do histórico e no instant analyzer;
  - marcar e desmarcar um falso positivo funciona de ponta a ponta com a PR-B1 a correr;
  - um repositório privado com a GitHub App mostra o STRIDE (vem do mesmo `loadDfd`).

---

### PR-B2: retirar o motor Python (backend, depois da PR-F integrada)

> Feito na branch `chore/remove-python-stride`, depois de a PR-F entrar na `dev` (frontend #20).

**Antes:** confirmar que a PR-F entrou e que nada no frontend (em nenhuma branch ativa) chama `/stride` ou `/stride/analyze`.

`refactor(stride): remove python engine` (como o `f60cb2c` do LINDDUN):
- Apagar:
  - `app/engines/` inteiro;
  - `app/routers/stride.py` e `app/schemas/stride.py`;
  - `tests/test_defensive_stride_engine.py` e `tests/test_stride_router.py`;
  - `scripts/export_stride_golden.py`, `tests/test_stride_golden.py` e `tests/fixtures/stride_golden/` (as fixtures vivem agora no frontend);
  - `doc/input.json`.
- `main.py`: tirar `stride` de `from app.routers import ...` e o `include_router(stride.router)`.
- README: tirar `GET /stride` e `POST /stride/analyze`; dizer que o STRIDE corre no frontend e o backend só guarda os falsos positivos.
- No frontend, o README das fixtures passa a dizer que o motor Python já não existe e que os `*.expected.json` estão congelados.

**Pronto quando:** `uv run pytest` passa, `grep -rn "engines\|StrideEngine" app main.py tests` não encontra nada e a CI passa.

---

## 5. Ordem de trabalho

```
Backend   B1.1 → B1.2 → B1.3 → B1.4 → B1.5 → B1.6 ──► PR-B1 ─────────────────────┐
Frontend  F0 → F1 → F2 → F3 → F4 → F5 → F6* → F7 ──► PR-F ─────────────────────────┴──► PR-B2
                                         * de ponta a ponta precisa da PR-B1 (até lá, mocks)
```
- A PR-B1 e os passos F0–F5 são independentes e podem avançar em paralelo.
- F4 é o portão: não se avança para a F5 sem o golden a passar.

## 6. Riscos e como se evitam

| Risco | Como se evita |
|---|---|
| Diferenças subtis Python→TS (`None`/`null`, `get` com default, ordem) | Golden com 3 grafos reais e 24 regras, mais os 35 unitários, todos comparados campo a campo (secção 3) |
| O merge da F0 traz de volta o LINDDUN antigo | A tabela de resolução da F0 e o apagar explícito dos ficheiros antigos |
| A `linddun-serverless` muda ou entra na `dev` entretanto | Antes da F0, `git fetch`. Se já estiver na `dev`, fazer merge da `dev` |
| Mudar `app/linddun/router.py` (B1.1) incomoda quem o fez | Mudança mínima, coberta pelos testes LINDDUN; avisar no PR |
| O motor ou o catálogo mudam antes da PR-B2 | O `test_stride_golden.py` falha; gerar de novo e copiar para o frontend |
| O filtro duplo (`analyzable` + filtro do motor) esconde componentes a mais | Comparar o número de findings antes e depois em 2 ou 3 repositórios reais durante a F7 |

## 7. Referências
- **Backend, LINDDUN:** `app/linddun/{models,router,schemas}.py`, `alembic/versions/*linddun*`, `tests/linddun/test_false_positives.py`
- **Backend, STRIDE:** `app/engines/stride/`, `app/routers/stride.py`, `app/schemas/stride.py`, `tests/test_defensive_stride_engine.py`, `tests/test_stride_golden.py`, `scripts/export_stride_golden.py`
- **Frontend `linddun-serverless`:** `src/linddun/{dfd,use-linddun,findings}.ts`, `src/linddun/engine/`, `src/linddun/false-positives/`, `src/linddun/components/linddun-results.tsx`, `src/lib/dfd/combine.ts`
- **Frontend `STRIDE_front`:** `src/lib/api/stride.ts`, `src/hooks/use-repository-stride.ts`, `src/components/dashboard/threats-tab.tsx`
