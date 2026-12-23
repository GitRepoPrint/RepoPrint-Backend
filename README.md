# RepoPrint-Backend

FastAPI service behind RepoPrint: accounts, Git statistics, the code-level data flow diagram, the repositories of each user, false positives and the analysis history. STRIDE and LINDDUN run in the frontend.

```sh
uv sync
uv run uvicorn main:app --reload      # http://localhost:8000
uv run pytest
```

## Endpoints

Everything except `/health*` and `/dfd`, `/dfd/stream` needs `Authorization: Bearer <Keycloak access token>`.

| Endpoint | Returns |
|---|---|
| `GET /health` | `{"status": "ok"}`, the process is alive |
| `GET /health/db` | `200` if PostgreSQL answers, `503` otherwise |
| `GET /health/ready` | PostgreSQL, Keycloak and MongoDB, each `ok`, `disabled` or `failed`; `503` if one failed |
| `GET /me`, `PATCH /me`, `GET /me/export`, `DELETE /me` | your account: read it, change your name, download your data, delete it |
| `GET /me/avatar`, `PUT /me/avatar`, `DELETE /me/avatar` | your photo (JPEG, up to 256 KB), only served to you |
| `GET /github/connect`, `POST /github/callback`, `GET /github/status`, `DELETE /github/connection` | link and unlink your GitHub account |
| `POST /github/signin/finish` | second step of signing in or up with GitHub |
| `GET /github/activity?url=` | commit, contributor, pull-request, branch, CI and license data |
| `GET /github/app/install`, `POST /github/app/callback`, `GET /github/app/status`, `DELETE /github/app/installations/{id}` | the GitHub App that reads private code |
| `GET /dfd?url=&group_by=directory\|file` | the code-level data flow diagram, as a graph (`docs/dfd-schema.md` in the root repository). Login optional |
| `GET /dfd/stream?url=&group_by=` | the same analysis as NDJSON, so a page can show real progress (see below). Login optional |
| `GET /dfd/source?url=` | the configuration files of a private repository, from a single archive download |
| `GET /repositories`, `POST /repositories`, `DELETE /repositories/{id}` | your repositories and the progress of their analysis |
| `PUT /repositories/analysis/stride_linddun` | the frontend reports that STRIDE and LINDDUN finished or failed |
| `GET`, `POST /repositories/{id}/history/snapshots` | recorded analyses, newest first; record one (201 if new, 200 if that commit was already recorded) |
| `GET`, `DELETE /repositories/{id}/history/snapshots/{snapshot_id}` | read one, decrypted, or delete it |
| `GET`, `POST /stride/false-positives`, `DELETE /stride/false-positives/{id}` | STRIDE threats you dismissed |
| `GET`, `POST /linddun/false-positives`, `DELETE /linddun/false-positives/{id}` | LINDDUN threats you dismissed |
| `GET`, `POST /teams`, `PATCH`, `DELETE /teams/{id}` | your teams, the ones you are in and ownership offers; create, rename or delete one |
| `POST /teams/{id}/repositories`, `PATCH`, `DELETE /teams/{id}/repositories/{repository_id}` | share a repository, share its history, stop sharing |
| `PUT /teams/{id}/members/{member_id}/permissions`, `DELETE /teams/{id}/members/{member_id}`, `DELETE /teams/{id}/membership` | set what a member sees, remove a member, leave a team |
| `POST /teams/{id}/invites`, `DELETE /teams/{id}/invites/{invite_id}`, `POST /team-invites/preview`, `POST /team-invites/accept` | single-use invites: a link valid for one hour plus a PIN with three attempts |
| `POST`, `DELETE /teams/{id}/transfer`, `POST /teams/{id}/transfer/accept` | offer the team to a member, withdraw or decline the offer, accept it |
| `GET /shared/repositories`, `GET /shared/repositories/{id}`, `GET /shared/repositories/{id}/history`, `GET /shared/repositories/{id}/history/{snapshot_id}` | what a member can open: the last recorded analysis and, if shared, the earlier ones |

`/dfd`, `/dfd/stream` and `/dfd/source` take `ref=` (branch, tag or commit; default `HEAD`). `/dfd` and `/dfd/stream` take `submodules=true` (signed in only): each GitHub submodule is analysed at its pinned commit, at most 8.

## Settings

Read from the environment or from a `.env` file.

| Variable | Default | Meaning |
|---|---|---|
| `GITHUB_TOKEN` | none | Raises GitHub's rate limit from 60 to 5,000 requests per hour. Read-only and public only: `/dfd` also uses it without login, and first asks GitHub if the repository is public. |
| `DB_HOST`, `DB_PORT`, `DB_NAME`, `DB_USER`, `DB_PASSWORD` | `localhost`, `5432`, `repoprint`, `repoprint`, none | PostgreSQL. |
| `KEYCLOAK_ISSUER`, `KEYCLOAK_JWKS_URL`, `KEYCLOAK_AUDIENCE` | local realm, derived, `repoprint-api` | How tokens are validated. |
| `KEYCLOAK_URL`, `KEYCLOAK_ADMIN_CLIENT_SECRET` | issuer, none | Admin API, to delete accounts. |
| `GITHUB_CLIENT_ID`, `GITHUB_CLIENT_SECRET`, `GITHUB_REDIRECT_URI`, `TOKEN_ENCRYPTION_KEY` | none, none, localhost, none | "Connect GitHub" OAuth App and the key that encrypts the tokens. |
| `GITHUB_APP_ID`, `GITHUB_APP_SLUG`, `GITHUB_APP_CLIENT_ID`, `GITHUB_APP_CLIENT_SECRET`, `GITHUB_APP_PRIVATE_KEY`, `GITHUB_APP_REDIRECT_URI` | none | GitHub App for private code. |
| `ACTIVITY_CACHE_TTL_SECONDS` | `600` | How long `/github/activity` answers are cached in memory. |
| `DFD_FETCH_METHOD` | `auto` | `auto` reads the code file by file (see "How the code is read"), falling back to the whole archive if that fails; `archive` always downloads the archive. |
| `DFD_FETCH_CONCURRENCY` | `48` | Requests to `raw.githubusercontent.com` at the same time (only without a token). |
| `GITHUB_RAW_URL` | `https://raw.githubusercontent.com` | Where raw files come from. |
| `CORS_ORIGINS` | `http://localhost:3000` | Origins (comma-separated, or `*`) whose pages may call this API from a browser. Read-only: GET, no cookies. |
| `MONGO_URL` | none | MongoDB connection string for the analysis history. Without it (or without the keys below) the history endpoints answer 503. |
| `MONGO_DB` | `repoprint` | Database name. Tests only run against a name ending in `_test`. |
| `HISTORY_MASTER_KEYS` | none | `id:key,id:key`, each key 32 random bytes in base64. Protects every snapshot's data key. |
| `HISTORY_ACTIVE_KEY_ID` | none | Which of those keys encrypts new snapshots. |
| `HISTORY_RETENTION_DAYS` | `365` | After this, MongoDB deletes the snapshot by itself. |
| `HISTORY_MAX_PER_REPO` | `50` | Analyses one user keeps per repository; when full, the oldest makes room. |
| `HISTORY_MIN_INTERVAL_MINUTES` | `60` | The same commit is not recorded again before this (`0` turns it off). |
| `HISTORY_MAX_PAYLOAD_BYTES` | `12582912` | Largest snapshot (BSON, before compression). |
| `HISTORY_RATE_LIMIT`, `HISTORY_RATE_WINDOW_SECONDS` | `10`, `60` | Recordings one user may make per window (`0` turns it off). |

### How the code is read

GitHub's archive (`/tarball`) is generated on the fly and downloads everything: 13 to 17 s for FastAPI (18 MB), and it never finishes for
something like the Linux kernel (250 MB, and GitHub answers 429). So `/dfd` lists the files with one Git Trees request (a very big
repository is listed folder by folder) and reads only the source files:

1. **With a `GITHUB_TOKEN`:** about 100 files per GraphQL request, asked for by blob sha (0.6 s per request; asking by path takes 2 to 5 s).
   Up to 2,500 files.
2. **Without a token:** one request per file to `raw.githubusercontent.com`, 48 at a time, up to 1,200 files (it has its own rate limit).
3. **If that fails** (the network, or most files cannot be read): the whole archive, as before. A repository that does not exist or a
   GitHub rate limit is an error and is not retried another way.

A repository with more source files than the limit is **sampled**: folders closest to the root first, one file per folder in turn so
that no huge folder (`drivers/` in Linux) takes everyone's place, and product code before tests, docs, examples and scripts. The result
says so (`meta.stats`: `files_found`, `files_parsed`, `sampled`, `listing_truncated`, `fetch_method`). Compiled files such as `.mo` are
never picked. Parsing a repository of 400 files or more is split over up to 4 processes (threads do not help: the GIL).

Measured (live): FastAPI 6.7 s (was 16 to 20 s); Django 11 s; Linux 33 to 40 s for a sample of 2,500 of 75,317 files (was a failure).

### Progress: `GET /dfd/stream`

Same parameters, guards and cache as `GET /dfd`; the answer is `application/x-ndjson`:

```
{"type":"progress","stage":"listing|downloading|parsing|building","done":120,"total":1046}   (total 0: not known)
{"type":"result","graph":{...}}                       the same graph as GET /dfd
{"type":"error","status":404,"detail":"..."}          the analysis failed (after it started)
```

A bad address, the per-client limit (429) and a busy server (503) are normal HTTP errors, before anything is streamed. A result that is
already cached is a single `result` line. If the client disconnects the work stops and the slot is given back.

### Protecting `/dfd`

`/dfd` downloads the repository archive (up to 100 MB) and parses it, and browsers call it directly, so it is guarded
(`app/services/guard.py`). All of this is in memory, per process.

| Variable | Default | Meaning |
|---|---|---|
| `DFD_CACHE_TTL_SECONDS` | `600` | A repository analysed in this time is answered from memory: instantly, and without spending GitHub's rate limit. `0` turns the cache off. |
| `DFD_CACHE_MAX_ENTRIES` | `32` | How many results are kept. |
| `DFD_RATE_LIMIT` | `10` | New analyses each client may start per window; the next gets `429` with `Retry-After`. Cached answers and bad addresses do not count. `0` turns it off. |
| `DFD_RATE_WINDOW_SECONDS` | `60` | The window. |
| `DFD_MAX_CONCURRENT` | `2` | Analyses running at the same time. |
| `DFD_QUEUE_TIMEOUT_SECONDS` | `10` | How long a request waits for a free slot before getting `503` with `Retry-After`. |
| `TRUST_FORWARDED_FOR` | `false` | Behind a reverse proxy every client arrives with the proxy's address, so set this to `true` to use the last address in `X-Forwarded-For` instead (the one the proxy wrote; this assumes a single proxy). Leave it `false` when the API is reachable directly: the header is then ignored, because a client could set it to anything. |

Login is optional on `/dfd`. A signed-in user can analyse a private repository when their GitHub account is linked and the GitHub App is installed on it; private results are cached per user.

## Analysis history

Opening a repository's dashboard records that analysis, so it can be looked at later. An entry is a whole analysis: the data flow diagram and the Git statistics together. `POST .../snapshots` takes only the diagram, as `{"dfd": {"overview", "detail", "partial"}}`: the overview the browser infers from the configuration, the code graph when there was one, and whether the reading was incomplete. The server cannot rebuild it, so both graphs are validated strictly (shape, unique ids, connections between existing components, size) and must be about the repository it is recorded under. They are stored as the page uses them, so a saved analysis is shown by the same pages as a live one. The Git statistics always come from the server, through the same code as `GET /github/activity`, and anything the client sends for them is ignored.

**Not repeated, never full.** The same commit is not recorded again within `HISTORY_MIN_INTERVAL_MINUTES` when the earlier entry already has every part (the answer is then 200 with that entry). When a repository reaches `HISTORY_MAX_PER_REPO` entries the oldest one makes room, so the automatic save keeps working.

**What is stored** (MongoDB, collection `analysis_snapshots`):

| Plain text | Encrypted |
|---|---|
| id, owner, repository, kind (`analysis`), dates, commit, branch, and a `summary` with the parts present and counts for each (nodes, edges, commits, contributors...) | the full analysis `{dfd: {overview, detail, partial}, git}`: BSON, compressed with zlib, sealed with AES-256-GCM |

Listing only reads the plain part, so it never decrypts anything. An entry is decrypted only when its owner opens it, and that read is audited (identifiers only, never content).

**Encryption.** Every entry has its own random data key. That key is itself encrypted with a master key from `HISTORY_MASTER_KEYS`, which only lives in the environment, never in the database. The record's id, owner, kind and schema version are bound to the ciphertext, so copying it to another record or user makes it unreadable. A copy of the database or a dump therefore holds only ciphertext. It does not protect against someone who has both the database and the master keys, such as a compromised backend.

Generate a key with `python -c "import os,base64; print(base64.b64encode(os.urandom(32)).decode())"`.

**Access.** Every query is filtered by the signed-in user; someone else's repository or entry answers 404. The exception is a repository shared with a team: members read the parts the owner allowed, through `/shared/repositories`. Without the history keys nothing is recorded, so members cannot open any analysis. Responses are `Cache-Control: no-store`. Recording is rate limited per user.

**Your data.** `GET /me/export` lists each entry's metadata and summary (not the encrypted content, which you open through the history endpoints). Deleting a repository or your account deletes its entries first; if MongoDB is down the request fails with 503 before anything else is deleted, so it can simply be repeated.

**Rotating the master key.** Add the new key next to the old one in `HISTORY_MASTER_KEYS`, set `HISTORY_ACTIVE_KEY_ID` to the new id, then run `uv run python -m scripts.rotate_history_key --check` followed by `uv run python -m scripts.rotate_history_key`. It only re-wraps the data keys (the content is not read or rewritten) and can be repeated. When it reports no failures, remove the old key. The `scripts/` folder is not in the Docker image, so run it from a checkout.

**Adding another part** (STRIDE, LINDDUN): add an entry to `PARTS` in `app/services/history/kinds.py` and give `record_snapshot` in `app/routers/history.py` its data. The storage and the other endpoints do not change.

**Tests.** `uv run pytest` runs everything that does not need a database. The MongoDB tests empty their collection, so they only run when `MONGO_URL` is set and `MONGO_DB` ends in `_test`:

```sh
MONGO_URL=mongodb://localhost:27017 MONGO_DB=repoprint_test uv run pytest tests/test_history_store.py
```

## Base de dados e migrações (Alembic)

O schema da base de dados (PostgreSQL) está definido pelos modelos em `app/models/`. O Alembic guarda cada mudança ao schema como um ficheiro em `alembic/versions/`, para que toda a gente tenha a mesma base de dados.

No `docker-compose.yml` do repositório `RepoPrint`, o serviço `migrate` corre `alembic upgrade head` sempre que o stack sobe, antes do backend. Só aplica as migrações que faltam.

### Subir e repor a base de dados

A partir da pasta `RepoPrint/`, com `POSTGRES_PASSWORD` definida no `.env` (ver `.env.example`):

```
docker compose up --build      # sobe db, migrate, backend e frontend
docker compose down            # pára, os dados ficam no volume
docker compose down -v         # pára e apaga os dados; no próximo up as migrações recriam tudo
docker compose up db           # só o Postgres, para usar o Alembic a partir do teu PC
```

### Confirmar que a base de dados está ativa

Depois do `docker compose up`, a partir de `RepoPrint/`:

| Comando | O que deves ver |
| --- | --- |
| `docker compose ps -a` | `db` e `backend` em `healthy`, e `migrate` em `Exited (0)` (terminou com sucesso) |
| `docker compose logs migrate` | `Running upgrade ... initial schema` na primeira vez; nas seguintes, nenhuma linha `Running upgrade` (nada a aplicar) |
| `curl localhost:8000/health/db` | `{"status":"ok"}` (`503` se o backend não chega à base de dados) |
| `docker compose exec db pg_isready -U repoprint -d repoprint` | `accepting connections` |
| `docker compose exec db psql -U repoprint -d repoprint -c '\dt'` | 23 linhas: as 22 tabelas e a `alembic_version` |
| `docker compose exec db psql -U repoprint -d repoprint -c 'select * from alembic_version'` | o id da última migração (o mesmo de `alembic heads`) |

Se mudaste `POSTGRES_USER` ou `POSTGRES_DB` no `.env`, usa os teus valores nos comandos `-U` e `-d`. Também podes ligar um cliente gráfico a `localhost:5433` (a `POSTGRES_PORT`).

Se o `migrate` ficar em `Exited (1)`, o backend não arranca. Vê o erro com `docker compose logs migrate`.

### Usar o Alembic no teu PC

1. Põe a ligação em `backend/.env` (o ficheiro está no `.gitignore`):

```
DB_HOST=localhost
DB_PORT=5433
DB_NAME=repoprint
DB_USER=repoprint
DB_PASSWORD=<a mesma POSTGRES_PASSWORD>
```

A porta é a `POSTGRES_PORT` do compose (5433 por defeito). Dentro do compose o backend usa `DB_HOST=db` e a porta 5432.

2. Corre os comandos a partir da pasta `backend/`, com o Postgres a correr:

| Comando | O que faz |
| --- | --- |
| `uv run alembic current` | mostra em que migração a base de dados está |
| `uv run alembic history` | lista as migrações, da mais recente para a mais antiga |
| `uv run alembic heads` | mostra a última migração (tem de haver só uma) |
| `uv run alembic upgrade head` | aplica as migrações que faltam |
| `uv run alembic downgrade -1` | desfaz a última migração |
| `uv run alembic check` | diz se os modelos têm mudanças sem migração |

### Alterar o schema

1. Muda ou cria o modelo em `app/models/`. Se criaste um ficheiro novo, importa as classes em `app/models/__init__.py`.
2. Gera a migração: `uv run alembic revision --autogenerate -m "o que mudou"`.
3. Abre o ficheiro gerado em `alembic/versions/` e confirma que faz o que queres. O Alembic não distingue renomear de apagar mais criar, e isso perde dados.
4. Aplica: `uv run alembic upgrade head`.
5. Corre os testes (ver abaixo).
6. Faz commit do modelo e da migração juntos.

Regras:

- Não edites uma migração que já esteja no `dev` ou que outra pessoa já aplicou. Cria uma nova.
- Não escrevas SQL em strings. Usa o ORM e as expressões do SQLAlchemy (`select`, `insert`, `delete`), que enviam os valores separados do SQL e evitam injeção de SQL.
- Não alteres a tabela `alembic_version` à mão.

### Duas branches com migrações

Se duas branches criarem uma migração a partir da mesma anterior, depois do merge há duas "heads" e o `alembic upgrade head` falha com `Multiple head revisions`. Resolve assim:

```
uv run alembic heads                      # confirma as duas heads
uv run alembic merge heads -m "merge"     # cria uma migração que as junta
```

Faz commit da migração nova. Há um teste (`test_there_is_a_single_migration_head`) que falha enquanto houver mais do que uma.

### Testes

Com um `GITHUB_TOKEN` no `backend/.env`, o teste que conta os pedidos ao GitHub falha: corre com `GITHUB_TOKEN= uv run pytest`.

Os testes da base de dados correm em Postgres a sério e **apagam todas as tabelas**, por isso só correm se `DB_NAME` acabar em `_test`. Sem isso ficam saltados.

```
docker compose exec db createdb -U repoprint repoprint_test    # uma vez, a partir de RepoPrint/
env DB_NAME=repoprint_test uv run pytest                        # a partir de backend/
```

### Problemas comuns

| Mensagem ou sintoma | Causa e solução |
| --- | --- |
| `password authentication failed` | O volume guarda a palavra-passe da primeira vez que foi criado. Mudar o `.env` depois não a altera. Usa a antiga ou corre `docker compose down -v` (apaga os dados). |
| `connection refused` | O Postgres não está a correr, ou estás a usar a porta errada. Do teu PC é a `POSTGRES_PORT` (5433), não a 5432. |
| `Multiple head revisions` | Ver "Duas branches com migrações". |
| `Can't locate revision identified by ...` | A base de dados tem uma migração que não existe na tua branch. Faz merge da branch que a criou, ou repõe a base de dados com `docker compose down -v`. |
| `alembic revision --autogenerate` gera uma migração vazia | O modelo novo não está importado em `app/models/__init__.py`, ou não mudaste nada. |
