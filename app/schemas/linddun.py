import uuid

from pydantic import BaseModel, ConfigDict, Field


class LinddunEvidence(BaseModel):
    detail: str= Field(max_length=1000)
    file: str | None= Field(default=None, max_length=1000)
    line: int | None= None


class LinddunThreat(BaseModel):
    """A ameaça que o motor (no frontend, src/linddun) detetou. Só o que interessa guardar: o texto da carta é oficial."""

    threat_id: str= Field(pattern=r"^(L|I|Nr|D|DD|U|Nc)[1-5]$")
    component_id: str= Field(min_length=1, max_length=1000)
    component_name: str | None= Field(default=None, max_length=1000)
    file_path: str | None= Field(default=None, max_length=1000)
    source: str | None= Field(default=None, max_length=1000)
    target: str | None= Field(default=None, max_length=1000)
    evidence: list[LinddunEvidence]= Field(default_factory=list, max_length=500)


class LinddunFalsePositiveIn(BaseModel):
    repository: str= Field(min_length=1, max_length=500)
    threat: LinddunThreat
    reason: str | None= Field(default=None, max_length=2000)


class LinddunFalsePositiveOut(BaseModel):
    model_config= ConfigDict(from_attributes=True)

    id: uuid.UUID
    threat_id: str
    component_id: str
    reason: str | None
