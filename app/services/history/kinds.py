"""O que um registo do histórico guarda: uma análise inteira, feita de partes (o diagrama, as estatísticas do Git, mais tarde STRIDE e LINDDUN).

Cada parte diz como se valida e arruma (`normalize`), que resumo em claro fica ao lado do conteúdo cifrado (`summarize`: só números, para
a lista não ter de decifrar nada) e de que repositório, commit e ramo vem. Para guardar mais uma parte basta acrescentar uma entrada a
PARTS: o armazenamento, a cifra e os endpoints não mudam.

O diagrama chega do navegador (é lá que a configuração e o código se juntam num só grafo; o servidor não o consegue refazer), por isso
valida-se com rigor: a forma, ids únicos, ligações entre nós que existem. O que o esquema não conhece (campos que só a interface usa)
guarda-se tal como veio, para a vista guardada ser igual à que se viu.
"""

from dataclasses import dataclass
from typing import Callable, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from app.schemas.activity import ActivityMetrics
from app.schemas.dfd import Confidence, Kind, Source

KIND= "analysis"
SCHEMA_VERSION= 1


class InvalidPart(Exception):
    """O que se quer guardar não tem a forma certa (ou não há nada para guardar)."""


class WrongRepository(Exception):
    """Uma parte é de outro repositório que não aquele a que o registo pertence."""


class _Loose(BaseModel):
    model_config= ConfigDict(extra="allow")


class _Provenance(_Loose):
    source: Source
    confidence: Confidence
    evidence: list[dict]= Field(min_length=1)


class _Node(_Loose):
    id: str
    kind: Kind
    name: str
    provenance: _Provenance


class _Edge(_Loose):
    id: str
    source: str
    target: str
    label: str
    provenance: _Provenance


class _Repository(_Loose):
    owner: str
    repo: str


class _Meta(_Loose):
    producer: Literal["browser-overview", "backend-detail", "combined"]
    generated_at: str


class StoredDfd(_Loose):
    schema_version: Literal["1"]
    repository: _Repository
    level: Literal["overview", "detail"]
    nodes: list[_Node]
    edges: list[_Edge]
    meta: _Meta

    @model_validator(mode="after")
    def edges_join_existing_nodes(self):
        ids= {node.id for node in self.nodes}
        if len(ids) != len(self.nodes) or any(edge.source not in ids or edge.target not in ids for edge in self.edges):
            raise ValueError("ids repetidos ou ligações a nós que não existem")
        return self


@dataclass(frozen=True)
class PartSpec:
    name: str
    normalize: Callable[[dict], dict]
    summarize: Callable[[dict], dict]
    repository: Callable[[dict], str]
    commit_sha: Callable[[dict], str | None]
    branch: Callable[[dict], str | None]


def _normalize_dfd(payload: dict) -> dict:
    try:
        return StoredDfd.model_validate(payload).model_dump(mode="json", exclude_unset=True)
    except (ValidationError, TypeError, ValueError):
        raise InvalidPart("O diagrama não tem a forma certa") from None


def _summarize_dfd(graph: dict) -> dict:
    by_kind= {"process": 0, "data_store": 0, "external_entity": 0}
    for node in graph["nodes"]:
        by_kind[node["kind"]]+= 1
    stats= graph["meta"].get("stats")
    stats= stats if isinstance(stats, dict) else {}
    languages= stats.get("languages") if isinstance(stats.get("languages"), dict) else {}
    ordered= sorted(((str(name), files) for name, files in languages.items() if isinstance(files, int)), key=lambda item: (-item[1], item[0]))
    flows= (graph.get("extra") or {}).get("flows")
    return {
        "nodes": len(graph["nodes"]),
        "edges": len(graph["edges"]),
        "flows": len(flows) if isinstance(flows, list) else 0,
        "processes": by_kind["process"],
        "data_stores": by_kind["data_store"],
        "external_entities": by_kind["external_entity"],
        "files_parsed": stats.get("files_parsed") if isinstance(stats.get("files_parsed"), int) else 0,
        "routes": stats.get("routes") if isinstance(stats.get("routes"), int) else 0,
        "sampled": stats.get("sampled") is True,
        "languages": [{"name": name, "files": files} for name, files in ordered],
    }


def _normalize_git(payload: dict) -> dict:
    # `cached` e `refresh_available_at` dizem como se serviu o pedido, não o que o repositório tem
    try:
        return ActivityMetrics.model_validate(payload).model_dump(mode="python", exclude={"cached", "refresh_available_at"})
    except (ValidationError, TypeError, ValueError):
        raise InvalidPart("As estatísticas do Git não têm a forma certa") from None


def _summarize_git(activity: dict) -> dict:
    ci= activity.get("ci") or {}
    license= activity.get("license") or {}
    branches= activity.get("branches") or {}
    return {
        "total_commits": activity["total_commits"],
        "active_contributors": activity["active_contributors"],
        "median_pr_merge_time": activity["median_pr_merge_time"],
        "open_issues": activity["open_issues"],
        "ci_passing": ci.get("passing"),
        "license": license.get("spdx_id"),
        "branches": branches.get("total"),
    }


PARTS: dict[str, PartSpec]= {
    "dfd": PartSpec(
        name="dfd", normalize=_normalize_dfd, summarize=_summarize_dfd,
        repository=lambda graph: f"{graph['repository']['owner']}/{graph['repository']['repo']}",
        commit_sha=lambda graph: graph["repository"].get("ref"), branch=lambda graph: None,
    ),
    "git": PartSpec(
        name="git", normalize=_normalize_git, summarize=_summarize_git,
        repository=lambda activity: f"{activity['owner']}/{activity['repo']}",
        commit_sha=lambda activity: activity.get("commit_sha"), branch=lambda activity: activity.get("default_branch"),
    ),
}
