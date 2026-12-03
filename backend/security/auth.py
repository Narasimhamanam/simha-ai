import asyncio
import os
from functools import lru_cache

import cachecontrol
import requests
from fastapi import Depends, Header, HTTPException
from google.auth import exceptions
from google.auth.transport.requests import Request
from google.oauth2.id_token import verify_firebase_token
from services.entitlement import get_user_entitlement
from dotenv import load_dotenv

load_dotenv()
ADMIN_EMAILS = {email.strip().lower() for email in os.getenv("ADMIN_EMAILS", "").split(",") if email.strip()}


@lru_cache(maxsize=1)
def certificate_transport():
    return Request(session=cachecontrol.CacheControl(requests.Session()))


async def get_current_user(authorization: str | None = Header(None)) -> dict:
    scheme, _, token = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise HTTPException(401, "Sign in to Simha AI.")
    project = os.getenv("FIREBASE_PROJECT_ID")
    if not project:
        raise HTTPException(503, "Firebase authentication is not configured.")
    try:
        claims = await asyncio.to_thread(verify_firebase_token, token, certificate_transport(), project)
    except exceptions.TransportError:
        raise HTTPException(503, "Firebase verification temporarily unavailable.")
    except (ValueError, exceptions.GoogleAuthError):
        raise HTTPException(401, "Invalid or expired sign-in token.")
    if claims.get("iss") != f"https://securetoken.google.com/{project}" or not claims.get("sub"):
        raise HTTPException(401, "Invalid sign-in token.")
    email = (claims.get("email") or "").strip().lower()
    if not email or claims.get("email_verified") is not True:
        raise HTTPException(403, "Verify your email address and sign in again.")
    return {"email": email, "uid": claims["sub"], "is_guest": False, "is_admin": email in ADMIN_EMAILS,
            "name": claims.get("name"), "picture": claims.get("picture")}


require_authenticated_user = get_current_user


async def require_active_premium(
    current_user: dict = Depends(require_authenticated_user),
) -> dict:
    """Ensures the caller holds an active Simha 7-Day Pass."""
    entitlement = await get_user_entitlement(current_user["email"], uid=current_user.get("uid"))
    if not entitlement.get("is_active"):
        raise HTTPException(
            status_code=403,
            detail={
                "error": "PREMIUM_REQUIRED",
                "message": "This feature requires an active Simha 7-Day Pass.",
                "upgrade_url": "/pricing",
            },
        )
    return current_user


async def require_admin(
    current_user: dict = Depends(require_authenticated_user),
) -> dict:
    """Ensures the caller has administrative privileges."""
    if not current_user.get("is_admin"):
        raise HTTPException(
            status_code=403,
            detail="Forbidden: Administrative privileges required.",
        )
    return current_user
