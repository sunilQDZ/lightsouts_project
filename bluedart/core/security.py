import secrets
from typing import Optional
from fastapi import HTTPException, status, Header, Depends, Request
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from bluedart.core.config import settings

security_basic = HTTPBasic(auto_error=False)

def require_api_key(
    x_api_key: Optional[str] = Header(None, alias="x-api-key", description="x-api-key")
) -> str:
    expected_key = getattr(settings, "API_TOKEN", "my_secret_123")
    
    if x_api_key and secrets.compare_digest(x_api_key, expected_key):
        return expected_key
        
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Unauthorized: Invalid or missing x-api-key"
    )

def require_docs_web_lock(
    request: Request,
    credentials: Optional[HTTPBasicCredentials] = Depends(security_basic)
) -> bool:
    expected_username = getattr(settings, "DOCS_USERNAME", "admin")
    expected_password = getattr(settings, "DOCS_PASSWORD", None) or getattr(settings, "API_TOKEN", "my_secret_123")
    
    query_key = request.query_params.get("api_key")
    header_key = request.headers.get("X-API-Key") or request.headers.get("x-api-key")
    if (header_key and secrets.compare_digest(header_key, expected_password)) or \
       (query_key and secrets.compare_digest(query_key, expected_password)):
        return True
        
    if credentials:
        user_ok = secrets.compare_digest(credentials.username, expected_username)
        pass_ok = secrets.compare_digest(credentials.password, expected_password)
        if user_ok and pass_ok:
            return True
            
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Incorrect username or password",
        headers={"WWW-Authenticate": "Basic"}
    )
