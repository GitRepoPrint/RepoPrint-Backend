from pydantic import Field

from app.schemas.false_positive import FalsePositiveIn, Threat


class LinddunThreat(Threat):
    threat_id: str= Field(pattern=r"^(L|I|Nr|D|DD|U|Nc)[1-5]$")


class LinddunFalsePositiveIn(FalsePositiveIn):
    threat: LinddunThreat
