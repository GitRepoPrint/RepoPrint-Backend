import uuid

from sqlalchemy import String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, CreatedAtMixin, IdMixin, foreign_key


class StrideFalsePositive(IdMixin, CreatedAtMixin, Base):
    """Ameaça STRIDE marcada como falso positivo por um utilizador, num repositório: só vale para ele. As ameaças não
    são persistidas (o motor corre no frontend), por isso guarda-se o que a identifica (a regra e o sítio do DFD) e as
    provas que tinha (`threat`)."""

    __tablename__= "stride_false_positives"
    __table_args__= (UniqueConstraint("user_id", "repository", "threat_id", "component_id", name="uq_stride_false_positives_user_threat"),)

    user_id: Mapped[uuid.UUID]= foreign_key("users.id")
    repository: Mapped[str]= mapped_column(String)
    threat_id: Mapped[str]= mapped_column(String, index=True)
    component_id: Mapped[str]= mapped_column(String)
    component_name: Mapped[str | None]= mapped_column(String)
    file_path: Mapped[str | None]= mapped_column(String)
    source: Mapped[str | None]= mapped_column(String)
    target: Mapped[str | None]= mapped_column(String)
    reason: Mapped[str | None]= mapped_column(Text)
    threat: Mapped[dict]= mapped_column(JSONB)
