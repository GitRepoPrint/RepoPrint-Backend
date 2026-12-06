"""Falsos positivos LINDDUN. A análise corre no frontend (src/linddun); o backend só guarda o que as pessoas marcam."""
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_session
from app.linddun.models import LinddunFalsePositive
from app.linddun.schemas import LinddunFalsePositiveIn, LinddunFalsePositiveOut
from app.models import User
from app.services import audit
from app.services.auth import get_current_user
from app.services.github import GitHubError, parse_repo_url

router= APIRouter(prefix="/linddun/false-positives", tags=["linddun"])


def _repository_url(repository: str) -> str:
    """O repositório sempre escrito da mesma forma, como em `repositories.url`."""
    try:
        owner, repo= parse_repo_url(repository if "://" in repository else f"https://github.com/{repository}")
    except GitHubError as error:
        raise HTTPException(error.status, error.message)
    return f"https://github.com/{owner}/{repo}".lower()


@router.get("", response_model=list[LinddunFalsePositiveOut])
async def list_false_positives(
    repository: str= Query(max_length=500),
    user: User= Depends(get_current_user),
    session: AsyncSession= Depends(get_session),
):
    url= _repository_url(repository)
    return list(await session.scalars(
        select(LinddunFalsePositive)
        .where(LinddunFalsePositive.user_id== user.id, LinddunFalsePositive.repository== url)
        .order_by(LinddunFalsePositive.created_at)
    ))


@router.post("", response_model=LinddunFalsePositiveOut, status_code=201)
async def mark_false_positive(body: LinddunFalsePositiveIn, user: User= Depends(get_current_user), session: AsyncSession= Depends(get_session)):
    url= _repository_url(body.repository)
    threat= body.threat
    values= {
        "component_name": threat.component_name, "file_path": threat.file_path,
        "source": threat.source, "target": threat.target, "reason": body.reason, "threat": threat.model_dump(mode="json"),
    }
    # Marcar outra vez a mesma ameaça do mesmo repositório só atualiza o motivo
    statement= (
        insert(LinddunFalsePositive)
        .values(user_id=user.id, repository=url, threat_id=threat.threat_id, component_id=threat.component_id, **values)
        .on_conflict_do_update(index_elements=["user_id", "repository", "threat_id", "component_id"], set_=values)
        .returning(LinddunFalsePositive)
    )
    saved= await session.scalar(statement, execution_options={"populate_existing": True})
    audit.record(session, "linddun.false_positive_marked", user_id=user.id, details={"threat_id": threat.threat_id})
    result= LinddunFalsePositiveOut.model_validate(saved)
    await session.commit()
    return result


@router.delete("/{false_positive_id}", status_code=204)
async def remove_false_positive(false_positive_id: uuid.UUID, user: User= Depends(get_current_user), session: AsyncSession= Depends(get_session)):
    found= await session.get(LinddunFalsePositive, false_positive_id)
    if found is None or found.user_id!= user.id:
        raise HTTPException(404, "Falso positivo não encontrado")
    audit.record(session, "linddun.false_positive_removed", user_id=user.id, details={"threat_id": found.threat_id})
    await session.delete(found)
    await session.commit()
    return Response(status_code=204)
