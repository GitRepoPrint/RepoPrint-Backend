from datetime import datetime

from pydantic import BaseModel, ConfigDict


class RecordSnapshotIn(BaseModel):
    """O diagrama completo que o navegador acabou de construir (configuração e código juntos). É opcional: se não se conseguiu fazer, guardam-se
    só as estatísticas do Git. Estas vêm sempre do servidor (nunca do cliente); o resto do corpo é ignorado."""

    dfd: dict | None= None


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
