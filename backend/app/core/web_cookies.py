"""
The website's cookie names and its cross-site request check, shared by the
login routes (app/routers/web_auth.py) and the data API (app/routers/miniapp.py).

Every state-changing request made with these cookies must carry the header
`X-Requested-With: garmin-ai`. A form or image on another site cannot add a
custom header, and a script on another site that tries is stopped by the
browser's CORS preflight, which this API never approves. That, together with
SameSite, is the CSRF protection.
"""

from fastapi import HTTPException, Request, status

ACCESS_COOKIE = "ga_access"
REFRESH_COOKIE = "ga_refresh"
ACCESS_PATH = "/api"
REFRESH_PATH = "/api/web/auth"
CSRF_HEADER = "X-Requested-With"
CSRF_VALUE = "garmin-ai"

SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


def require_same_site(request: Request) -> None:
    if request.method in SAFE_METHODS:
        return
    if request.headers.get(CSRF_HEADER) != CSRF_VALUE:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="missing request header")
