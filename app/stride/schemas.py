from typing import Literal

from pydantic import Field

from app.schemas.false_positive import FalsePositiveIn, Threat

StrideCategory= Literal[
    "Spoofing", "Tampering", "Repudiation", "Information Disclosure", "Denial of Service", "Elevation of Privilege",
]


class StrideThreat(Threat):
    threat_id: str= Field(pattern=r"^STRIDE-[STRIDE]-\d{2}$")
    category: StrideCategory


class StrideFalsePositiveIn(FalsePositiveIn):
    threat: StrideThreat
