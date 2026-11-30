"""Os tipos de análise que o histórico sabe guardar.

Cada tipo diz como arrumar o resultado (`normalize`), que resumo em claro fica ao lado do conteúdo cifrado (`summarize`: só números, para
a lista não ter de decifrar nada) e de que commit e ramo vem. Para guardar mais um tipo (STRIDE, LINDDUN) basta acrescentar uma entrada
a KINDS: o esquema, o armazenamento e os endpoints não mudam.
"""

from dataclasses import dataclass
from typing import Callable

from app.schemas.activity import ActivityMetrics
from app.schemas.dfd import DfdGraph


class UnknownKind(Exception):
    pass


@dataclass(frozen=True)
class KindSpec:
    name: str
    schema_version: int
    normalize: Callable[[dict], dict]
    summarize: Callable[[dict], dict]
    commit_sha: Callable[[dict], str | None]
    branch: Callable[[dict], str | None]


def _normalize_dfd(payload: dict) -> dict:
    return DfdGraph.model_validate(payload).model_dump(mode="python")


def _summarize_dfd(graph: dict) -> dict:
    by_kind= {"process": 0, "data_store": 0, "external_entity": 0}
    for node in graph["nodes"]:
        by_kind[node["kind"]]+= 1
    stats= graph["meta"].get("stats") or {}
    languages= sorted(((name, files) for name, files in (stats.get("languages") or {}).items()), key=lambda item: (-item[1], item[0]))
    return {
        "nodes": len(graph["nodes"]),
        "edges": len(graph["edges"]),
        "flows": len(graph["extra"]["flows"]),
        "processes": by_kind["process"],
        "data_stores": by_kind["data_store"],
        "external_entities": by_kind["external_entity"],
        "files_parsed": stats.get("files_parsed", 0),
        "routes": stats.get("routes", 0),
        "sampled": bool(stats.get("sampled", False)),
        "languages": [{"name": name, "files": files} for name, files in languages],
    }


def _normalize_git(payload: dict) -> dict:
    # `cached` e `refresh_available_at` dizem como se serviu o pedido, não o que o repositório tem
    return ActivityMetrics.model_validate(payload).model_dump(mode="python", exclude={"cached", "refresh_available_at"})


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


KINDS: dict[str, KindSpec]= {
    "dfd": KindSpec(
        name="dfd", schema_version=1, normalize=_normalize_dfd, summarize=_summarize_dfd,
        commit_sha=lambda graph: (graph.get("repository") or {}).get("ref"), branch=lambda graph: None,
    ),
    "git": KindSpec(
        name="git", schema_version=1, normalize=_normalize_git, summarize=_summarize_git,
        commit_sha=lambda activity: activity.get("commit_sha"), branch=lambda activity: activity.get("default_branch"),
    ),
}


def spec_for(kind: str) -> KindSpec:
    spec= KINDS.get(kind) if isinstance(kind, str) else None
    if spec is None:
        raise UnknownKind("Tipo de análise desconhecido")
    return spec
