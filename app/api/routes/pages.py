"""Issue page links in a signed-in chat and serve them without cookies."""

from __future__ import annotations

import re
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, StrictBool

from app.api.routes.accounts import SESSION_COOKIE, session_for, session_of
from app.services import pages
from app.services.agent_core import workspace
from app.services.agent_core.service import AgentCoreService
from app.services.isolation import safe_fs

router = APIRouter(prefix="/pages", tags=["pages"])


class PageRequest(BaseModel):
    session_id: str
    path: str
    internet: StrictBool = False


@router.post("")
def open_page(request: Request, payload: PageRequest) -> dict:
    profile = session_for(request)
    if profile is None:
        raise HTTPException(401, "Sign in to see this page.")
    try:
        detail = AgentCoreService().detail(payload.session_id)
        files = (detail["delivery"] or {}).get("pages", [])
        path = pages.relative(payload.path)
        if path not in files:
            raise ValueError
        root = workspace.repo_root(detail["session"]["repo_id"])
        document = pages.Document(pages.read(root, path)[0])
        if document.build:
            raise ValueError
        token = pages.issue(profile["id"], root, payload.internet)
    except (LookupError, OSError, ValueError, RuntimeError) as exc:
        raise HTTPException(404, "Neo could not open this page. Check the folder.") from exc
    # A sign-out could have finished while the change list was being read.
    cookie = request.cookies.get(SESSION_COOKIE)
    if cookie and session_of(cookie) is None:
        pages.revoke(profile["id"])
        raise HTTPException(401, "Sign in to see this page.")
    return {
        "url": f"/api/pages/{token}/{quote(path)}",
        "files": files,
        "internet": document.internet,
    }


def is_page_read(request: Request) -> bool:
    return request.method in {"GET", "HEAD"} and bool(
        re.fullmatch(r"/api/pages/[^/]+/.*", request.scope["path"], re.S)
    )


def page_source(request: Request) -> str:
    host = request.headers.get("host", "")
    if not re.fullmatch(r"(?:[a-zA-Z0-9.-]+|\[[a-fA-F0-9:]+\])(?::[0-9]+)?", host):
        return "'none'"
    return f"{request.url.scheme}://{host}/api/pages/"


def _headers(request: Request, token: str, access: pages.Access | None) -> dict[str, str]:
    source = page_source(request)
    local = "data: blob:"
    if access and source != "'none'":
        local = f"{source}{token}/ {local}"
    policy = [
        "sandbox allow-scripts allow-forms allow-modals allow-pointer-lock",
        f"default-src {local} 'unsafe-inline' 'unsafe-eval'",
        f"connect-src {local}",
        "form-action 'none'",
        "frame-ancestors 'self'",
        "base-uri 'none'",
        "object-src 'none'",
        "frame-src 'none'",
        f"worker-src {local}",
    ]
    if access and access.internet:
        policy.extend(
            [
                f"script-src {local} 'unsafe-inline' 'unsafe-eval' https:",
                f"style-src {local} 'unsafe-inline' https:",
                f"font-src {local} https:",
                f"img-src {local} https:",
                f"media-src {local} https:",
            ]
        )
    return {
        "Content-Security-Policy": "; ".join(policy),
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
        "Cache-Control": "no-store",
        "Cross-Origin-Resource-Policy": "cross-origin",
        "Access-Control-Allow-Origin": "null",
        "X-DNS-Prefetch-Control": "off",
        "Permissions-Policy": (
            "camera=(), microphone=(), geolocation=(), clipboard-read=(), clipboard-write=(), "
            "display-capture=(), payment=(), usb=(), serial=(), hid=(), bluetooth=(), "
            "accelerometer=(), gyroscope=(), magnetometer=(), fullscreen=()"
        ),
    }


@router.api_route("/{token}/{path:path}", methods=["GET", "HEAD"], include_in_schema=False)
def page_file(request: Request, token: str, path: str) -> Response:
    access = pages.lookup(token)
    headers = _headers(request, token, access)
    try:
        if not access or safe_fs.root_identity(access.root) != access.identity:
            raise ValueError
        if not path or path.endswith("/"):
            path += "index.html"
        data, media = pages.read(access.root, path)
        if media == "text/html":
            framed = request.headers.get("sec-fetch-dest") == "iframe"
            data = pages.render(data, token, path, framed=framed)
        if (
            pages.lookup(token) is not access
            or safe_fs.root_identity(access.root) != access.identity
        ):
            raise ValueError
    except (OSError, ValueError, RuntimeError):
        return Response(status_code=404, headers=headers)
    headers["Content-Length"] = str(len(data))
    return Response(b"" if request.method == "HEAD" else data, media_type=media, headers=headers)
