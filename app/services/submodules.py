import re
from dataclasses import dataclass

MAX_SUBMODULES= 8
MAX_REF_LENGTH= 200
REF= re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]*$")
SECTION= re.compile(r'^\s*\[submodule\s+"(?P<name>[^"]+)"\s*\]\s*$')
ENTRY= re.compile(r"^\s*(?P<key>path|url)\s*=\s*(?P<value>.+?)\s*$")
HTTPS= re.compile(r"^(?:https?|git)://(?:[^@/]+@)?github\.com/(?P<owner>[\w.-]+)/(?P<repo>[\w.-]+?)(?:\.git)?/?$", re.IGNORECASE)
SSH= re.compile(r"^(?:ssh://)?git@github\.com[:/](?P<owner>[\w.-]+)/(?P<repo>[\w.-]+?)(?:\.git)?/?$", re.IGNORECASE)
RELATIVE= re.compile(r"^\.\./(?P<repo>[\w.-]+?)(?:\.git)?/?$")

NOT_LISTED= "not_in_gitmodules"
UNSUPPORTED_HOST= "unsupported_host"
OVER_LIMIT= "over_limit"
NOT_FOUND= "not_found"
APP_NOT_INSTALLED= "app_not_installed"
RATE_LIMITED= "rate_limited"
FAILED= "failed"


def valid_ref(ref: str) -> bool:
    return len(ref) <= MAX_REF_LENGTH and bool(REF.match(ref)) and ".." not in ref and "//" not in ref and not ref.endswith(("/", ".lock"))


@dataclass
class Submodule:
    path: str
    sha: str
    owner: str | None= None
    repo: str | None= None
    reason: str | None= None


def parse_gitmodules(text: str) -> dict[str, str]:
    urls: dict[str, str]= {}
    current: dict[str, str]= {}

    def close():
        if "path" in current and "url" in current:
            urls[current["path"].strip("/")]= current["url"]

    for line in text.splitlines():
        if SECTION.match(line):
            close()
            current= {}
            continue
        entry= ENTRY.match(line)
        if entry:
            current[entry["key"]]= entry["value"]
    close()
    return urls


def _named(owner: str, repo: str) -> tuple[str, str] | None:
    return None if {owner, repo} & {".", ".."} else (owner, repo)


def resolve_url(url: str, parent_owner: str) -> tuple[str, str] | None:
    for pattern in (HTTPS, SSH):
        found= pattern.match(url)
        if found:
            return _named(found["owner"], found["repo"])
    relative= RELATIVE.match(url)
    return _named(parent_owner, relative["repo"]) if relative else None


def find_submodules(gitlinks: list[dict], gitmodules: str | None, parent_owner: str) -> list[Submodule]:
    urls= parse_gitmodules(gitmodules) if gitmodules else {}
    found: list[Submodule]= []
    for link in sorted(gitlinks, key=lambda item: item["path"]):
        path= link["path"]
        url= urls.get(path)
        if url is None:
            found.append(Submodule(path, link["sha"], reason=NOT_LISTED))
            continue
        resolved= resolve_url(url, parent_owner)
        if resolved is None:
            found.append(Submodule(path, link["sha"], reason=UNSUPPORTED_HOST))
        else:
            found.append(Submodule(path, link["sha"], resolved[0], resolved[1]))
    return found


def describe(submodule: Submodule, analyzed: bool= False, reason: str | None= None, files_parsed: int | None= None) -> dict:
    return {
        "path": submodule.path,
        "repo": f"{submodule.owner}/{submodule.repo}" if submodule.owner else None,
        "sha": submodule.sha,
        "analyzed": analyzed,
        "reason": reason or submodule.reason,
        "files_parsed": files_parsed,
    }


def _evidence_key(item: dict) -> str:
    return f"{item.get('file')}|{item.get('line')}|{item.get('note')}"


def _merge_evidence(first: list[dict], second: list[dict]) -> list[dict]:
    seen= {_evidence_key(item) for item in first}
    return [*first, *(item for item in second if _evidence_key(item) not in seen)]


def _prefixed(path: str, prefix: str) -> str:
    return prefix if path == "." else f"{prefix}/{path}"


def merge_submodule(graph: dict, other: dict, submodule: Submodule) -> None:
    group= f"process:{submodule.path}"
    source= f"{submodule.owner}/{submodule.repo}"
    redirect: dict[str, str]= {}
    for node in other["nodes"]:
        if node["kind"] == "process":
            redirect[node["id"]]= f"process:{_prefixed(node['path'], submodule.path)}"

    def rid(identifier: str) -> str:
        return redirect.get(identifier, identifier)

    nodes= {node["id"]: node for node in graph["nodes"]}
    nodes.setdefault(group, {
        "id": group, "kind": "process", "name": submodule.path.rsplit("/", 1)[-1], "technology": None, "tags": ["submodule"],
        "parent": None, "path": submodule.path,
        "provenance": {"source": "code", "confidence": "high", "evidence": [{"note": f"git submodule {source} at {submodule.sha[:7]}"}]},
        "extra": {"submodule": {"repo": source, "sha": submodule.sha}},
    })
    for node in other["nodes"]:
        identifier= rid(node["id"])
        if identifier in nodes:
            known= nodes[identifier]
            known["provenance"]["evidence"]= _merge_evidence(known["provenance"]["evidence"], node["provenance"]["evidence"])
            continue
        copy= {**node, "id": identifier}
        if node["kind"] == "process":
            copy["path"]= _prefixed(node["path"], submodule.path)
            copy["parent"]= group if identifier != group else None
        nodes[identifier]= copy

    edges= {edge["id"]: edge for edge in graph["edges"]}
    for edge in other["edges"]:
        origin, target= rid(edge["source"]), rid(edge["target"])
        identifier= f"{origin}->{target}:{edge['label']}"
        if identifier in edges:
            known= edges[identifier]
            known["provenance"]["evidence"]= _merge_evidence(known["provenance"]["evidence"], edge["provenance"]["evidence"])
            continue
        edges[identifier]= {**edge, "id": identifier, "source": origin, "target": target}

    def site(value: dict) -> dict:
        return {**value, "file": f"{submodule.path}/{value['file']}"} if value.get("file") else value

    flows= [
        {
            **flow,
            "id": f"{submodule.path}: {flow['id']}",
            "process": rid(flow["process"]),
            "file": f"{submodule.path}/{flow['file']}",
            "resources": [{**r, "id": rid(r["id"]), "path": [rid(step) for step in r["path"]], "site": site(r["site"])} for r in flow["resources"]],
        }
        for flow in other["extra"]["flows"]
    ]
    graph["nodes"]= list(nodes.values())
    graph["edges"]= list(edges.values())
    graph["extra"]["flows"]= [*graph["extra"]["flows"], *flows]
