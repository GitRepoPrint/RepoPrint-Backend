FROM python:3.14-slim

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    PYTHONUNBUFFERED=1 \
    PATH="/app/.venv/bin:$PATH"

ARG APT_DAY=""
RUN : "$APT_DAY" \
 && apt-get update \
 && apt-get upgrade -y \
 && rm -rf /var/lib/apt/lists/* \
 && python -m pip uninstall -y pip

WORKDIR /app

COPY pyproject.toml uv.lock ./
RUN --mount=from=ghcr.io/astral-sh/uv:0.11.7,source=/uv,target=/bin/uv \
    uv sync --frozen --no-dev --no-install-project

COPY main.py alembic.ini ./
COPY app ./app
COPY alembic ./alembic

RUN useradd --system --create-home repoprint
USER repoprint

# O tree-sitter-language-pack descarrega cada analisador de linguagem na primeira vez que o usa. Em execução isso falha por tempo
# esgotado (e o repositório ficava sem essa linguagem), por isso descarregam-se aqui, uma vez, e ficam dentro da imagem.
RUN python -c "from tree_sitter_language_pack import download; \
download('python javascript typescript tsx java go rust ruby php csharp c cpp kotlin scala swift lua perl dart elixir haskell html bash nginx dockerfile sql'.split())"

EXPOSE 8000

CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]