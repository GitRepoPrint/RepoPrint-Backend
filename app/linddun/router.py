from app.linddun.models import LinddunFalsePositive
from app.linddun.schemas import LinddunFalsePositiveIn
from app.routers.false_positives import false_positives_router

router= false_positives_router("linddun", LinddunFalsePositive, LinddunFalsePositiveIn)
