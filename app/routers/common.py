from contextlib import contextmanager

from fastapi import HTTPException, Request

from app.services.github import GitHubError
from app.services.guard import Lease, RateLimiter


def public_status(error: GitHubError) -> int:
    """Um 401 do GitHub é do token do servidor ou da ligação, e nunca da sessão de quem pede."""
    return 502 if error.status== 401 else error.status


@contextmanager
def github_errors():
    try:
        yield
    except GitHubError as error:
        raise HTTPException(public_status(error), error.message) from None


def check_limit(limiter: RateLimiter, client: str) -> None:
    wait= limiter.check(client)
    if wait > 0:
        raise HTTPException(429, "Demasiados pedidos: tente mais tarde", headers={"Retry-After": str(int(wait) + 1)})


async def take_lease(request: Request) -> Lease:
    guard= request.app.state.guard
    check_limit(guard.limiter, guard.client_id(request.client.host if request.client else None, request.headers.get("x-forwarded-for")))
    lease= await guard.lease()
    if lease is None:
        raise HTTPException(503, "Servidor ocupado: tente mais tarde", headers={"Retry-After": "10"})
    return lease
