from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.services.history.kinds import KINDS


class CreateSnapshotsIn(BaseModel):
    """O que se pede é só *que* análises guardar. O conteúdo nunca vem do cliente: é o servidor que o produz."""

    kinds: list[str]= Field(min_length=1, max_length=len(KINDS))

    @field_validator("kinds")
    @classmethod
    def known_and_unique(cls, kinds: list[str]) -> list[str]:
        if any(kind not in KINDS for kind in kinds) or len(set(kinds)) != len(kinds):
            raise ValueError(f"Tipos de análise válidos (sem repetir): {', '.join(KINDS)}")
        return kinds


class SnapshotOut(BaseModel):
    model_config= ConfigDict(from_attributes=True)

    id: str
    kind: str
    schema_version: int
    created_at: datetime
    expires_at: datetime
    commit_sha: str | None
    branch: str | None
    summary: dict


class SnapshotDetailOut(SnapshotOut):
    payload: dict
