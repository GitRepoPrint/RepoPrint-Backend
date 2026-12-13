import uuid
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

StrideCategory= Literal[
    "Spoofing", "Tampering", "Repudiation", "Information Disclosure", "Denial of Service", "Elevation of Privilege",
]


class StrideEvidence(BaseModel):
    detail: str= Field(max_length=1000)
    file: str | None= Field(default=None, max_length=1000)
    line: int | None= None


class StrideThreat(BaseModel):
    """A ameaça que o motor (no frontend, src/stride) detetou. Só o que interessa guardar: o texto da regra está no catálogo."""

    threat_id: str= Field(pattern=r"^STRIDE-[STRIDE]-\d{2}$")
    component_id: str= Field(min_length=1, max_length=1000)
    component_name: str | None= Field(default=None, max_length=1000)
    file_path: str | None= Field(default=None, max_length=1000)
    source: str | None= Field(default=None, max_length=1000)
    target: str | None= Field(default=None, max_length=1000)
    category: StrideCategory
    evidence: list[StrideEvidence]= Field(default_factory=list, max_length=500)


class StrideFalsePositiveIn(BaseModel):
    repository: str= Field(min_length=1, max_length=500)
    threat: StrideThreat
    reason: str | None= Field(default=None, max_length=2000)


class StrideFalsePositiveOut(BaseModel):
    model_config= ConfigDict(from_attributes=True)

    id: uuid.UUID
    threat_id: str
    component_id: str
    reason: str | None
