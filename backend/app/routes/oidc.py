"""Moonsbow Identity OIDC login (Authorization Code + PKCE)."""
import base64, hashlib, os, secrets
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode, quote
import requests
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from jose import jwt
from jose.jwk import construct
from sqlalchemy.orm import Session
from backend.app.auth import create_access_token, get_password_hash
from backend.app.config import SECRET_KEY
from backend.app.database import get_db
from backend.app.models import User

router = APIRouter(tags=["oidc"])
ISSUER = os.getenv("OIDC_ISSUER", "https://auth.moonsbow.com/idp").rstrip("/")
CLIENT_ID = os.getenv("OIDC_CLIENT_ID", "podcash")
REDIRECT_URI = os.getenv("OIDC_REDIRECT_URI", "https://api.podcash.app.moonsbow.com/api/auth/oidc/callback")
FRONTEND = os.getenv("OIDC_FRONTEND_URL", "https://podcash.app.moonsbow.com").rstrip("/")

def _emails(name):
    return {e.strip().lower() for e in os.getenv(name, "").split(",") if e.strip()}

@router.get("/oidc/login")
def oidc_login():
    if not os.getenv("OIDC_CLIENT_SECRET"):
        raise HTTPException(503, "Moonsbow Identity is not configured yet")
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    state, nonce = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    cookie = jwt.encode({"state": state, "nonce": nonce, "verifier": verifier,
                         "exp": datetime.now(timezone.utc) + timedelta(minutes=10)},
                        SECRET_KEY, algorithm="HS256")
    params = {"response_type": "code", "client_id": CLIENT_ID, "redirect_uri": REDIRECT_URI,
              "scope": "openid profile email", "state": state, "nonce": nonce,
              "code_challenge": challenge, "code_challenge_method": "S256"}
    resp = RedirectResponse(f"{ISSUER}/oauth2/authorize?{urlencode(params)}")
    resp.set_cookie("podcash_oidc", cookie, max_age=600, httponly=True, secure=True,
                    samesite="lax", path="/api/auth/oidc")
    return resp

@router.get("/oidc/callback")
def oidc_callback(request: Request, code: str = "", state: str = "", db: Session = Depends(get_db)):
    secret = os.getenv("OIDC_CLIENT_SECRET", "")
    raw = request.cookies.get("podcash_oidc", "")
    try:
        saved = jwt.decode(raw, SECRET_KEY, algorithms=["HS256"])
    except Exception:
        raise HTTPException(400, "Invalid OIDC state")
    if not code or state != saved.get("state"):
        raise HTTPException(400, "Invalid OIDC callback")
    token_resp = requests.post(f"{ISSUER}/oauth2/token", data={
        "grant_type": "authorization_code", "code": code, "redirect_uri": REDIRECT_URI,
        "code_verifier": saved["verifier"]}, auth=(CLIENT_ID, secret), timeout=15)
    if not token_resp.ok:
        raise HTTPException(401, "Moonsbow Identity token exchange failed")
    id_token = token_resp.json().get("id_token", "")
    header = jwt.get_unverified_header(id_token)
    jwks = requests.get(f"{ISSUER}/jwks", timeout=15).json()
    key = next((k for k in jwks.get("keys", []) if k.get("kid") == header.get("kid")), None)
    if not key:
        raise HTTPException(401, "Unknown Moonsbow Identity signing key")
    claims = jwt.decode(id_token, construct(key).to_pem().decode(), algorithms=["RS256"],
                        audience=CLIENT_ID, issuer=ISSUER)
    if claims.get("nonce") != saved.get("nonce"):
        raise HTTPException(401, "Invalid OIDC nonce")
    email = str(claims.get("email", "")).lower()
    if not email or claims.get("email_verified") is not True:
        raise HTTPException(403, "Verified email required")
    allowed = _emails("OIDC_ALLOWED_EMAILS")
    if allowed and email not in allowed:
        raise HTTPException(403, "This Moonsbow account is not allowed in Podcash")
    admins = _emails("OIDC_ADMIN_EMAILS")
    user = db.query(User).filter(User.username == email).first()
    if user is None:
        user = User(username=email, password_hash=get_password_hash(secrets.token_urlsafe(32)),
                    is_admin=(email in admins if admins else True))
        db.add(user); db.commit(); db.refresh(user)
    elif admins:
        user.is_admin = email in admins; db.commit()
    app_token = create_access_token(data={"sub": user.username})
    resp = RedirectResponse(f"{FRONTEND}/auth/callback#token={quote(app_token)}&username={quote(email)}")
    resp.delete_cookie("podcash_oidc", path="/api/auth/oidc")
    return resp
