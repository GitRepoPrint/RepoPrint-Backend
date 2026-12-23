import asyncio
import logging

from app.db.session import get_sessionmaker
from app.models import User
from app.services import analysis_stages, github_app, github_oauth
from app.services.github import get_activity
from app.services.github_app import GitHubAppError
from app.services.guard import DfdGuard

logger= logging.getLogger(__name__)


async def _git(open_session: analysis_stages.SessionFactory, user: User, owner: str, repo: str) -> None:
    try:
        async with analysis_stages.tracked(open_session, user, owner, repo, "git"):
            async with open_session() as session:
                token= await github_oauth.user_token(session, user.id)
            await get_activity(owner, repo, token=token, scope=str(user.id))
    except Exception:
        logger.info("background git stage failed for %s/%s", owner, repo)


async def _dfd(guard: DfdGuard, open_session: analysis_stages.SessionFactory, user: User, owner: str, repo: str, private: bool) -> None:
    from app.routers import dfd as dfd_router

    run= analysis_stages.StageRun(open_session, user, owner, repo, "dfd")
    await run.begin()
    lease= None
    try:
        token= None
        if private:
            async with open_session() as session:
                token= await github_app.private_token(session, user, owner, repo)
            if token is None:
                await run.end(False, analysis_stages.NEEDS_APP)
                return
        lease= await guard.lease()
        if lease is None:
            await run.end(False, analysis_stages.PENDING)
            return
        result= await dfd_router._analyse_repository(owner, repo, "directory", token=token)
        key= (owner.lower(), repo.lower(), "directory")
        dfd_router._remember(guard, ("private", str(user.id), *key) if token else key, result)
        await run.end(True)
    except GitHubAppError as error:
        await run.end(False, analysis_stages.NEEDS_APP if error.code== github_app.NOT_INSTALLED else analysis_stages.FAILED)
    except Exception:
        logger.info("background dfd stage failed for %s/%s", owner, repo)
        await run.end(False)
    finally:
        if lease is not None:
            lease.release()


async def run_initial(guard: DfdGuard, user: User, owner: str, repo: str, private: bool, open_session: analysis_stages.SessionFactory | None= None) -> None:
    open_session= open_session or get_sessionmaker()
    try:
        await asyncio.gather(_git(open_session, user, owner, repo), _dfd(guard, open_session, user, owner, repo, private))
    except Exception:
        logger.exception("background analysis crashed for %s/%s", owner, repo)
