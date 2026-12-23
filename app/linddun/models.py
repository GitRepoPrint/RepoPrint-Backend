from app.db.base import Base
from app.db.false_positive import FalsePositiveMixin, one_per_place


class LinddunFalsePositive(FalsePositiveMixin, Base):
    __tablename__= "linddun_false_positives"
    __table_args__= one_per_place(__tablename__)
