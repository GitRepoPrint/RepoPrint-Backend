import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

STAGES= ("git", "dfd", "stride_linddun")


class RepositoryIn(BaseModel):
    url: str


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
