"""`/privacy` and `/data-deletion` — the public pages Meta requires (Phase 9.5).

Meta will not publish an app without a privacy policy URL and data-deletion
instructions, and an unpublished app receives NO real WhatsApp messages —
only test webhooks sent from the App Dashboard (found live, 2026-10-03). So
these pages gate WhatsApp going live, which is why they ship with it.

The text is user-editable content (`content/legal/*.html`, CLAUDE.md's
`content/` convention): an operator changes wording without touching code.
`${operator_name}`, `${contact}`, `${updated}` and `${base_url}` are filled
from settings with `safe_substitute`, values HTML-escaped. Read per request —
these pages are hit by a reviewer and the odd visitor, never on a hot path,
so an edit shows on the next load with no cache to invalidate.
"""

from __future__ import annotations

import html
from string import Template

from fastapi import APIRouter, HTTPException, status
from fastapi.responses import HTMLResponse

from app.config import get_settings

router = APIRouter(tags=["legal"])

#: Bump when content/legal/*.html changes meaningfully — it is the date the
#: pages show, and a privacy policy's date is part of what it promises.
LAST_UPDATED = "3 October 2026"

_PAGES = {"privacy": "privacy.html", "data-deletion": "data-deletion.html"}


def render_legal_page(name: str) -> str:
    settings = get_settings()
    path = settings.content_dir / "legal" / _PAGES[name]
    if not path.is_file():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
    email = (settings.legal_contact_email or "").strip()
    contact = (
        f'<a href="mailto:{html.escape(email, quote=True)}">{html.escape(email)}</a>'
        if email
        # Visible, not invented: a privacy page must never point at an inbox
        # nobody reads. Production should set LEGAL_CONTACT_EMAIL.
        else "<em>(contact address not configured — set LEGAL_CONTACT_EMAIL)</em>"
    )
    return Template(path.read_text(encoding="utf-8")).safe_substitute(
        operator_name=html.escape(settings.legal_operator_name),
        contact=contact,
        updated=LAST_UPDATED,
        base_url=html.escape((settings.public_base_url or "").rstrip("/"), quote=True),
    )


@router.get("/privacy", include_in_schema=False)
async def privacy_page() -> HTMLResponse:
    return HTMLResponse(render_legal_page("privacy"))


@router.get("/data-deletion", include_in_schema=False)
async def data_deletion_page() -> HTMLResponse:
    return HTMLResponse(render_legal_page("data-deletion"))
