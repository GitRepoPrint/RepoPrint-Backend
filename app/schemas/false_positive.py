import uuid

from pydantic import BaseModel, Field


class ThreatEvidence(BaseModel):
    detail: str= Field(max_length=1000)
    file: str | None= Field(default=None, max_length=1000)
    line: int | None= None


class Threat(BaseModel):
    """A ameaça que o motor (no frontend) detetou. Só o que interessa guardar: o texto da regra ou da carta está no catálogo."""

    threat_id: str
    component_id: str= Field(min_length=1, max_length=1000)
    component_name: str | None= Field(default=None, max_length=1000)
    file_path: str | None= Field(default=None, max_length=1000)
    source: str | None= Field(default=None, max_length=1000)
    target: str | None= Field(default=None, max_length=1000)
    evidence: list[ThreatEvidence]= Field(default_factory=list, max_length=500)


class FalsePositiveIn(BaseModel):
    repository: str= Field(min_length=1, max_length=500)
    threat: Threat
    reason: str | None= Field(default=None, max_length=2000)
    shared: uuid.UUID | None= None
