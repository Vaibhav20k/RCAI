# API authentication for mutating endpoints.
import hmac
from typing import Optional

from fastapi import Header, HTTPException, Request

from backend.config import get_settings

LOCAL_CLIENTS = {"127.0.0.1", "::1", "localhost", "testclient"}  # testclient = Starlette in-process test client


def require_api_key(request: Request, x_api_key: Optional[str] = Header(None, alias="X-API-Key"),
                    authorization: Optional[str] = Header(None)) -> str:
    """Returns the caller identity. With RCAI_API_KEY unset, only loopback callers may mutate (dev mode)."""
    key = get_settings().RCAI_API_KEY
    supplied = x_api_key or (authorization[7:].strip() if authorization and authorization.startswith("Bearer ") else None)
    if key:
        if supplied and hmac.compare_digest(supplied, key):
            return "api-key"
        raise HTTPException(status_code=401, detail="missing or invalid API key")
    host = request.client.host if request.client else ""
    if host in LOCAL_CLIENTS:
        return f"local:{host}"
    raise HTTPException(status_code=401, detail="RCAI_API_KEY is not configured; mutating requests are only accepted from localhost")
