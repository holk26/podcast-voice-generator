"""Moonsbow Identity OIDC login (Authorization Code + PKCE)."""
import base64, hashlib, hmac, logging, os, secrets, time, traceback
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode, quote
import requests
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from jose import jwt, JWTError
from jose.jwk import construct
from sqlalchemy.orm import Session
from backend.app.auth import create_access_token, get_password_hash
from backend.app.config import SECRET_KEY
from backend.app.database import get_db
from backend.app.models import User

router = APIRouter(tags=["oidc"])
log = logging.getLogger("podcash.oidc")
ISSUER = os.getenv("OIDC_ISSUER", "https://auth.moonsbow.com/idp").rstrip("/")
CLIENT_ID = os.getenv("OIDC_CLIENT_ID", "podcash")
REDIRECT_URI = os.getenv("OIDC_REDIRECT_URI", "https://api.podcash.app.moonsbow.com/api/auth/oidc/callback")
FRONTEND = os.getenv("OIDC_FRONTEND_URL", "https://podcash.app.moonsbow.com").rstrip("/")

def _derive(label, state):
    return base64.urlsafe_b64encode(hmac.new(SECRET_KEY.encode(), f"{label}:{state}".encode(), hashlib.sha256).digest()).rstrip(b"=").decode()

def _make_state():
    payload = f"{int(time.time())}.{secrets.token_urlsafe(24)}"
    sig = _derive("state", payload)
    return f"{payload}.{sig}"

def _valid_state(state):
    try:
        ts, rand, sig = state.split(".")
        return abs(time.time()-int(ts)) < 600 and hmac.compare_digest(sig, _derive("state", f"{ts}.{rand}"))
    except Exception:
        return False

def _emails(name):
    return {e.strip().lower() for e in os.getenv(name, "").split(",") if e.strip()}

@router.get("/oidc/login")
def oidc_login():
    if not os.getenv("OIDC_CLIENT_SECRET"):
        raise HTTPException(503, "Moonsbow Identity is not configured yet")
    state = _make_state()
    verifier, nonce = _derive("verifier", state), _derive("nonce", state)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    params = {"response_type": "code", "client_id": CLIENT_ID, "redirect_uri": REDIRECT_URI,
              "scope": "openid profile email", "state": state, "nonce": nonce,
              "code_challenge": challenge, "code_challenge_method": "S256"}
    return RedirectResponse(f"{ISSUER}/oauth2/authorize?{urlencode(params)}")

@router.get("/oidc/callback")
def oidc_callback(request: Request, code: str = "", state: str = "", error: str = "", error_description: str = "", db: Session = Depends(get_db)):
    try:
        return _oidc_callback(code, state, error, error_description, db)
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001 - surface the real cause instead of a bare 500
        log.exception("OIDC callback failed")
        traceback.print_exc()
        raise HTTPException(500, f"OIDC callback failed: {type(exc).__name__}: {exc}")

def _oidc_callback(code, state, error, error_description, db):
    secret = os.getenv("OIDC_CLIENT_SECRET", "")
    if error:
        raise HTTPException(400, f"Moonsbow Identity error: {error} {error_description}".strip())
    if not code or not _valid_state(state):
        raise HTTPException(400, "Invalid OIDC callback")
    saved = {"verifier": _derive("verifier", state), "nonce": _derive("nonce", state)}
    token_resp = requests.post(f"{ISSUER}/oauth2/token", data={
        "grant_type": "authorization_code", "code": code, "redirect_uri": REDIRECT_URI,
        "code_verifier": saved["verifier"]}, auth=(CLIENT_ID, secret), timeout=15)
    if not token_resp.ok:
        log.error("OIDC token exchange failed %s: %s", token_resp.status_code, token_resp.text[:500])
        raise HTTPException(401, f"Moonsbow Identity token exchange failed ({token_resp.status_code}): {token_resp.text[:300]}")
    tokens = token_resp.json()
    id_token = tokens.get("id_token")
    if not id_token:
        raise HTTPException(401, f"Moonsbow Identity returned no id_token (keys: {sorted(tokens)})")
    header = jwt.get_unverified_header(id_token)
    jwks = requests.get(f"{ISSUER}/jwks", timeout=15).json()
    key = next((k for k in jwks.get("keys", []) if k.get("kid") == header.get("kid")), None)
    if not key:
        raise HTTPException(401, "Unknown Moonsbow Identity signing key")
    try:
        claims = jwt.decode(id_token, construct(key).to_pem().decode(), algorithms=["RS256"],
                            audience=CLIENT_ID, issuer=ISSUER, options={"leeway": 120}, access_token=tokens.get("access_token"))
    except JWTError as exc:
        log.error("OIDC id_token validation failed: %s", exc)
        raise HTTPException(401, f"Invalid Moonsbow Identity id_token: {exc}")
    if claims.get("nonce") != saved.get("nonce"):
        raise HTTPException(401, "Invalid OIDC nonce")
    email = str(claims.get("email", "")).lower()
    verified = claims.get("email_verified") is True
    if (not email or not verified) and tokens.get("access_token"):
        # Some IdPs put email claims only in userinfo, not the id_token.
        info = requests.get(f"{ISSUER}/oauth2/userinfo",
                            headers={"Authorization": f"Bearer {tokens['access_token']}"}, timeout=15)
        if info.ok:
            data = info.json()
            email = email or str(data.get("email", "")).lower()
            verified = verified or data.get("email_verified") is True
    if not email:
        raise HTTPException(403, f"Moonsbow Identity returned no email claim (claims: {sorted(claims)})")
    if not verified:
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
    app_token = create_access_token({"sub": email, "is_admin": bool(user.is_admin)})
    return RedirectResponse(f"{FRONTEND}/auth/callback#token={quote(app_token)}&username={quote(email)}")
