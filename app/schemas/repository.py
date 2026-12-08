import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

STAGES= ("git", "dfd", "stride_linddun")


class RepositoryIn(BaseModel):
    url: str


class StrideLinddunReportIn(BaseModel):
    """O aviso do frontend: o STRIDE e o LINDDUN correm no navegador. `repository` é "owner/repo" ou o URL do GitHub."""
    repository: str= Field(min_length=1, max_length=500)
    status: Literal["completed", "failed"]


class AnalysisOut(BaseModel):
    stages: dict[str, str]= Field(default_factory=lambda: {stage: "pending" for stage in STAGES})
    last_analysis_at: datetime | None= None


class RepositoryOut(BaseModel):
    model_config= ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    url: str
    provider: str
    is_private: bool
    default_branch: str | None
    created_at: datetime
    analysis: AnalysisOut= Field(default_factory=AnalysisOut)
