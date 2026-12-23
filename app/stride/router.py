from app.stride.models import StrideFalsePositive
from app.stride.schemas import StrideFalsePositiveIn
from app.routers.false_positives import false_positives_router

router= false_positives_router("stride", StrideFalsePositive, StrideFalsePositiveIn)
