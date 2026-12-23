# SPDX-License-Identifier: AGPL-3.0-or-later
"""Page-render routes (HTML), mounted three times in main.py:

- at ``/`` — the unprefixed default routes (``x-default`` for SEO,
  serves the operator-default locale)
- at ``/de`` — German-locale URLs
- at ``/en`` — English-locale URLs

Each route reads ``request.state.locale`` (set by ``LocaleMiddleware``)
and renders the same template — the per-request translator in the
context decides whether the user sees DE or EN copy.

The pricing-gated pages (``/pricing``, ``/enterprise``) honour
``settings.pricing_page_enabled`` and 404 on self-host deployments
that don't run the commercial offer. The account pages (``/login``,
``/register``, ``/dashboard`` …) 404 where the instance has no accounts,
and the legal pages (``/impressum``, ``/privacy``, ``/terms``) where its
operator has put no text of their own in ``OPERATOR_PAGES_DIR``.
"""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import Response

from app.api.routes.ai import _TEXT_EXTS as REDACT_TEXT_FORMATS
from app.api.routes.pdf_pages import INSERT_FORMATS
from app.compressors.image import _SUPPORTED_FORMATS as IMAGE_COMPRESS_FMTS
from app.compressors.video import _SUPPORTED_FORMATS as VIDEO_COMPRESS_FMTS
from app.converters.registry import get_public_conversions, get_supported_conversions
from app.core import catalog
from app.core import email as email_mod
from app.core import operator_pages
from app.core import pricing as pricing_mod
from app.core.compress_content import get_compress_content
from app.core.config import settings
from app.core.convert_pairs import (
    SEARCH_WORDS,
    SPELLINGS,
    accept_attr,
    format_label,
    get_pair_content,
    related_pairs,
)
from app.core.csp import use_csp_profile
from app.core.device_check_content import get_device_check_content
from app.core.engine import engine_modules, engine_url
from app.core.i18n import localized_context, normalize_locale
from app.core.operator_pages import OperatorPage
from app.core.pdf_tools_content import get_pdf_tool_content
from app.core.redact_content import get_redact_content
from app.core.templates import templates
from app.core.tools_content import get_tools_content
from app.core.video_audio_content import get_video_audio_content
from app.core.video_gif_content import get_video_gif_content
from app.db.base import accounts_enabled

router = APIRouter(include_in_schema=False)
# /docs (the English-only API explorer) lives on its own router, which
# app/main.py mounts once at the root — not under /de and /en like `router`.
docs_router = APIRouter(include_in_schema=False)

# The pages that embed the converter (partials/convert_tool.html). Its result
# card shows a converted image from a blob: URL (app.js), which only the
# "hybrid" CSP profile allows (app/core/csp.py).
_CONVERTER_PAGES = frozenset(
    {"index.html", "compress.html", "convert_pair.html", "video_to_gif.html", "video_to_mp3.html"}
)


def _render(request: Request, name: str, **extra: object) -> Response:
    if name in _CONVERTER_PAGES:
        use_csp_profile(request.scope, "hybrid")
    return templates.TemplateResponse(request, name, context=localized_context(request, **extra))


def _not_found(request: Request) -> Response:
    return templates.TemplateResponse(
        request, "404.html", context=localized_context(request), status_code=404
    )


def _render_account_page(request: Request, name: str, **extra: object) -> Response:
    # Accounts live in the database. Without one (Community Edition) nothing
    # on these pages can work: the auth API answers 503, and the
    # forgot-password form even reports an email it never sent. So the pages
    # 404 there, same gating shape as /pricing; the navigation and the
    # developer teaser link none of them.
    if not accounts_enabled():
        return _not_found(request)
    return _render(request, name, **extra)


# /formats hub — bucket the live @register registry by source-format category
# for display. The page renders whatever the registry actually returns (always
# accurate), so this map is presentation-only: anything unmapped lands in the
# "other" bucket rather than vanishing from the page.
_FORMAT_CATEGORY: dict[str, str] = {}
for _fmt in (
    "heic",
    "heif",
    "jpg",
    "jpeg",
    "png",
    "webp",
    "avif",
    "bmp",
    "tiff",
    "tif",
    "gif",
    "ico",
):
    _FORMAT_CATEGORY[_fmt] = "image"
for _fmt in ("docx", "txt", "pdf", "md", "markdown", "html", "htm", "eml", "rtf", "odt", "pdfa"):
    _FORMAT_CATEGORY[_fmt] = "document"
for _fmt in ("xlsx", "xls", "csv", "json", "ods"):
    _FORMAT_CATEGORY[_fmt] = "spreadsheet"
for _fmt in ("mp3", "wav", "flac", "ogg", "m4a", "aac", "wma", "opus"):
    _FORMAT_CATEGORY[_fmt] = "audio"
for _fmt in ("mp4", "avi", "mov", "mkv", "webm", "flv", "wmv"):
    _FORMAT_CATEGORY[_fmt] = "video"

# Display order of the category buckets on /formats.
_CATEGORY_ORDER: tuple[str, ...] = (
    "image",
    "document",
    "spreadsheet",
    "audio",
    "video",
    "other",
)


def _related(paths, locale: str) -> list[dict]:
    """``[{label, path}]`` for the catalogue pages at ``paths`` this deployment
    serves, under their catalogue names (a switched-off page drops out, G5)."""
    links = []
    for path in paths:
        page = catalog.get(path)
        if page is not None:
            links.append({"label": page.label[locale], "path": path})
    return links


def _tool_sections(locale: str) -> list[tuple[str, list[dict]]]:
    """The /tools catalogue: ``[(family, [card, ...]), ...]`` in the sections of
    ``catalog.sections()``.

    A card's text is the tool's ``blurb``; a convert page reuses the hero line
    of its own page, so /tools makes no claim the page itself doesn't.
    """

    def card(page: catalog.Page) -> dict:
        if page.blurb:
            desc = page.blurb[locale]
        else:
            desc = get_pair_content(*catalog.pair_of(page.path), locale)["hero"]
        return {"path": page.path, "title": page.label[locale], "desc": desc}

    return [(family, [card(page) for page in tools]) for family, tools in catalog.sections()]


def _fold(formats) -> list[str]:
    """``formats`` with other spellings under their first name (SPELLINGS),
    each once, sorted."""
    return sorted({SPELLINGS.get(fmt, fmt) for fmt in formats})


def _listed_conversions() -> dict[str, list[str]]:
    """The conversions as /formats lists them: ``get_public_conversions()``
    (identity pairs like ``pdf -> pdf`` dropped) with other spellings of a
    format folded into its first name, so each conversion counts once and
    "JPG to JPEG" isn't one. The registry keeps both spellings; every pair
    listed here exists in it under these names."""
    listed: dict[str, set[str]] = {}
    for src, targets in get_public_conversions().items():
        for tgt in targets:
            src_name, tgt_name = SPELLINGS.get(src, src), SPELLINGS.get(tgt, tgt)
            if src_name != tgt_name:
                listed.setdefault(src_name, set()).add(tgt_name)
    return {src: sorted(targets) for src, targets in listed.items()}


def _grouped_conversions() -> list[tuple[str, list[tuple[str, list[str]]]]]:
    """Group the listed conversions by source-format category for the template.

    Shape: ``[(category_key, [(src, [tgts]), ...]), ...]`` in
    ``_CATEGORY_ORDER`` with empty categories dropped. Sorted so the page is
    deterministic (review-friendly, stable for the render-snapshot test).

    Uses ``_listed_conversions()`` — this is a user-facing listing, and a
    same-format "conversion" would be a silent no-op re-save.
    ``convert_pair_page`` below still validates against the raw
    ``get_supported_conversions()`` registry.
    """
    conversions = _listed_conversions()
    buckets: dict[str, list[tuple[str, list[str]]]] = {c: [] for c in _CATEGORY_ORDER}
    for src in sorted(conversions):
        cat = _FORMAT_CATEGORY.get(src, "other")
        buckets[cat].append((src, sorted(conversions[src])))
    return [(cat, buckets[cat]) for cat in _CATEGORY_ORDER if buckets[cat]]


# The video tool pages: one page per target for every video format (a GIF,
# the sound as an MP3) instead of a pair page per container.
_VIDEO_TOOL_PAGES: dict[str, str] = {
    "gif": "/convert/video-to-gif",
    "mp3": "/convert/video-to-mp3",
}


def _pair_pages() -> dict[tuple[str, str], str]:
    """``{(src, tgt): path}`` for the conversions with a page of their own:
    the catalogue's pair pages, and for every video format the registry turns
    into a GIF or an MP3, /convert/video-to-gif or /convert/video-to-mp3."""
    pages = {catalog.pair_of(page.path): page.path for page in catalog.pages(kind="convert")}
    conversions = get_public_conversions()
    for tgt, path in _VIDEO_TOOL_PAGES.items():
        if catalog.get(path) is None:
            continue
        for src, targets in conversions.items():
            if tgt in targets and _FORMAT_CATEGORY.get(src) == "video":
                pages[(src, tgt)] = path
    return pages


def _tool_formats() -> dict[str, list[str]]:
    """``{path: formats}`` for the tool pages of the catalogue: the formats
    each takes, and the one it makes where that is another (Video to GIF,
    Video to MP3), for the format search on /formats. Each list comes from
    the code that decides what the tool accepts. tests/test_format_search.py
    checks that the keys are exactly the catalogue's tool pages."""
    pair_pages = _pair_pages()
    video_tools = {
        path: _fold([*(src for (src, _), p in pair_pages.items() if p == path), tgt])
        for tgt, path in _VIDEO_TOOL_PAGES.items()
    }
    return {
        "/pdf/compress": ["pdf"],
        "/pdf/split": ["pdf"],
        "/pdf/extract": ["pdf"],
        "/pdf/insert": _fold(INSERT_FORMATS),
        "/compress": _fold([*IMAGE_COMPRESS_FMTS, *VIDEO_COMPRESS_FMTS]),
        **video_tools,
        "/redact": _fold([*REDACT_TEXT_FORMATS, "docx", "xlsx"]),
    }


def _format_search(locale: str) -> dict:
    """What /formats needs for its format search: a label per format, the
    search words (SPELLINGS + SEARCH_WORDS, a category word standing for all
    its formats) and the tool chips, each with its formats. Only formats the
    page lists count, so a word never points at a format the page lacks."""
    conversions = _listed_conversions()
    tool_formats = _tool_formats()
    listed = set(conversions) | {tgt for targets in conversions.values() for tgt in targets}
    listed |= set(_fold([*IMAGE_COMPRESS_FMTS, *VIDEO_COMPRESS_FMTS]))
    tools = [
        {
            "path": page.path,
            "label": page.label[locale],
            "formats": [f for f in tool_formats.get(page.path, []) if f in listed],
        }
        for page in catalog.pages(kind="tool")
    ]
    words = {}
    for word, targets in {**{k: (v,) for k, v in SPELLINGS.items()}, **SEARCH_WORDS}.items():
        formats = {
            fmt
            for target in targets
            for fmt in listed
            if fmt == target or _FORMAT_CATEGORY.get(fmt) == target
        }
        if formats:
            words[word] = sorted(formats)
    return {
        "format_labels": {fmt: format_label(fmt) for fmt in sorted(listed)},
        "search_words": words,
        "tool_chips": tools,
    }


@router.get("/")
async def index(request: Request):
    # The homepage tier teaser mirrors /pricing's display contract (limits
    # from quotas.py, price strings from PRICE_*_DISPLAY env) so the two
    # surfaces can't drift — see app/core/pricing.py for the centralised
    # source. On self-host deployments the teaser is wrapped in
    # ``{% if pricing_enabled %}`` and these values stay unused; passing
    # them unconditionally keeps the template free of route-coupled
    # conditionals.
    locale = normalize_locale(getattr(request.state, "locale", settings.lang_default))
    return _render(
        request,
        "index.html",
        anon_plan=pricing_mod.anonymous_plan(locale),
        plans={p.tier: p for p in pricing_mod.saas_plans(locale)},
        saas_prices_configured=pricing_mod.saas_prices_configured(),
        price_currency=pricing_mod.price_currency(),
        # Homepage-only quick actions inside the shared convert_tool.html
        # partial, shown before a file is picked — no other route sets this.
        # They come from the page catalogue, grouped by their /tools section
        # and under the same names the tools carry on /tools and in the footer.
        quick_action_groups=[
            (
                family,
                [
                    {"path": page.path, "label": page.label[locale], "icon": page.icon}
                    for page in chips
                ],
            )
            for family, chips in catalog.quick_action_sections()
        ],
    )


@router.get("/formats")
async def formats_page(request: Request):
    # Ungated, always-present content hub built from the live converter
    # registry. It's the sitemap-listed landing page for format discovery,
    # a real unique-content page (not thin), and the anchor for the future
    # per-pair pages (Phase 2). Category labels are translated in the
    # template; the data is presentation-only.
    locale = normalize_locale(getattr(request.state, "locale", settings.lang_default))
    return _render(
        request,
        "formats.html",
        format_groups=_grouped_conversions(),
        compress_image=_fold(IMAGE_COMPRESS_FMTS),
        compress_video=_fold(VIDEO_COMPRESS_FMTS),
        # Every matrix chip is a link: to the pair's own page where the
        # catalogue has one, else to the homepage converter pre-set by a
        # "#convert=<src>-to-<tgt>" fragment (app.js) — no page of its own,
        # so no thin pages for search engines. Read per request, like every
        # other catalogue view (G5).
        pair_pages=_pair_pages(),
        # The format search above the list (format-filter.js): labels,
        # search words and the tool chips with their formats.
        **_format_search(locale),
    )


@router.get("/tools")
async def tools_page(request: Request):
    # Operations-first hub (IA rework PR 2) — ungated and always-on. Every
    # tool page of the catalogue gets a card, grouped by file type; a gated
    # tool (/redact) drops out with its switch.
    locale = normalize_locale(getattr(request.state, "locale", settings.lang_default))
    return _render(
        request,
        "tools.html",
        content=get_tools_content(locale),
        sections=_tool_sections(locale),
    )


@router.get("/device-check")
async def device_check_page(request: Request):
    # The local engine's test page: does a device compress a large photo in
    # its browser fast enough? Served only with LOCAL_TOOLS_ENABLED, like the
    # engine itself, under the strict CSP profile, and listed nowhere: not in
    # the page catalogue (so neither in the sitemap nor llms.txt,
    # tests/test_catalog.py _NOT_LISTED), and with noindex in its header.
    if not settings.local_tools_enabled:
        return _not_found(request)
    use_csp_profile(request.scope, "local")
    locale = normalize_locale(getattr(request.state, "locale", settings.lang_default))
    response = _render(
        request,
        "device_check.html",
        content=get_device_check_content(locale),
        engine_url=engine_url(),
        engine_modules=engine_modules(),
    )
    response.headers["X-Robots-Tag"] = "noindex, nofollow"
    return response


@router.get("/compress")
async def compress_page(request: Request):
    # Image/video target-size landing page (IA rework PR 4) — ungated core
    # OSS feature, same posture as /pdf/{tool} below. Embeds the same tool
    # partial as the homepage, pre-set to Compress mode via preset_mode (a
    # data-attribute read by app.js — see partials/convert_tool.html).
    locale = normalize_locale(getattr(request.state, "locale", settings.lang_default))
    page = catalog.get("/compress")
    return _render(
        request,
        "compress.html",
        content=get_compress_content(locale),
        crumb=page.label[locale],
        related=_related(page.related, locale),
        preset_mode="compress",
    )


@router.get("/convert/video-to-gif")
async def video_to_gif_page(request: Request):
    # Video → GIF (#266) gets one page for every video format, not seven pair
    # pages. Declared before /convert/{pair_slug}, whose slug parser expects a
    # single source format. The converter is pre-set to GIF (preset_target,
    # read by app.js once a video is chosen); it still takes any file.
    locale = normalize_locale(getattr(request.state, "locale", settings.lang_default))
    page = catalog.get("/convert/video-to-gif")
    return _render(
        request,
        "video_to_gif.html",
        content=get_video_gif_content(locale),
        crumb=page.label[locale],
        related=_related(page.related, locale),
        preset_target="gif",
    )


@router.get("/convert/video-to-mp3")
async def video_to_mp3_page(request: Request):
    # Video → audio: one page for every video format, like /convert/video-to-gif
    # and declared before /convert/{pair_slug} for the same reason. Pre-set to
    # MP3; the other audio targets are in the converter's list.
    locale = normalize_locale(getattr(request.state, "locale", settings.lang_default))
    page = catalog.get("/convert/video-to-mp3")
    return _render(
        request,
        "video_to_mp3.html",
        content=get_video_audio_content(locale),
        crumb=page.label[locale],
        related=_related(page.related, locale),
        preset_target="mp3",
    )


@router.get("/convert/{pair_slug}")
async def convert_pair_page(request: Request, pair_slug: str):
    # Per-pair landing page (Phase 2), e.g. /convert/jpg-to-pdf. The page exists
    # only when it is in the page catalogue, curated content exists in
    # convert_pairs.PAIR_CONTENT AND the conversion is actually registered —
    # anything else 404s, which structurally prevents thin auto-generated pages
    # (penalty-safe). The embedded tool is pre-set to this pair via
    # preset_source/preset_target (read by app.js).
    src, sep, tgt = pair_slug.lower().partition("-to-")
    locale = normalize_locale(getattr(request.state, "locale", settings.lang_default))
    page = catalog.get(f"/convert/{pair_slug.lower()}")
    pair = get_pair_content(src, tgt, locale) if sep and page else None
    if pair is None or tgt not in get_supported_conversions().get(src, []):
        return _not_found(request)
    return _render(
        request,
        "convert_pair.html",
        content=pair,
        crumb=page.label[locale],
        related=_related([f"/convert/{s}-to-{t}" for s, t in related_pairs(src, tgt)], locale),
        preset_source=src,
        preset_target=tgt,
        preset_accept=accept_attr(src),
    )


def _operator_page(request: Request, page: OperatorPage) -> Response:
    # The operator's own text (app/core/operator_pages.py); without one in
    # any language the page does not exist here.
    locale = normalize_locale(getattr(request.state, "locale", settings.lang_default))
    text = operator_pages.text(page, locale)
    if text is None:
        return _not_found(request)
    return _render(request, "operator_page.html", page=page, text=text)


@router.get("/impressum")
@router.get("/imprint")  # EN-locale URL alias; same handler, same page
async def impressum(request: Request):
    return _operator_page(request, OperatorPage.IMPRESSUM)


@router.get("/privacy")
async def privacy(request: Request):
    return _operator_page(request, OperatorPage.PRIVACY)


@router.get("/terms")
async def terms(request: Request):
    return _operator_page(request, OperatorPage.TERMS)


@router.get("/security")
async def security_page(request: Request):
    # Human-readable companion to /.well-known/security.txt. The
    # security.txt Policy field points here, so this page must always
    # render — even on a self-host deployment that hasn't customised the
    # contact alias (in that case it falls back to the upstream default
    # security@filemorph.io, which is at least reachable rather than dead).
    return _render(request, "security.html")


@router.get("/contact")
async def contact_page(request: Request):
    # Ungated — the Impressum links here (DDG §5 second contact channel),
    # and the form is useful for self-hosters who set
    # CONTACT_FORM_RECIPIENT_EMAIL. When no address is configured,
    # ``contact_email`` is "" and the template hides the "email us
    # directly" line and the "Write an email instead" button. The form
    # still renders; without SMTP its POST answers 503 and the page says
    # sending is not set up (docs/email-setup.md).
    return _render(request, "contact.html", contact_email=email_mod.operator_recipient())


@router.get("/login")
async def login_page(request: Request):
    return _render_account_page(request, "login.html")


@router.get("/register")
async def register_page(request: Request):
    # With mail set up the form asks only for the address: the password is
    # chosen on the page the emailed link opens (/complete-registration).
    return _render_account_page(
        request, "register.html", register_by_email=email_mod.smtp_configured()
    )


@router.get("/complete-registration")
async def complete_registration_page(request: Request):
    # The registration email links here. complete-registration.js reads the
    # #token= fragment and POSTs it with the chosen password.
    return _render_account_page(request, "complete-registration.html")


@router.get("/forgot-password")
async def forgot_password_page(request: Request):
    return _render_account_page(request, "forgot-password.html")


@router.get("/reset-password")
async def reset_password_page(request: Request):
    return _render_account_page(request, "reset-password.html")


@router.get("/verify-email")
async def verify_email_page(request: Request):
    # NEU-B.3 (slice b): the email link points here. The page-level JS
    # reads the #token= fragment (older links: ?token=) and POSTs it to
    # /api/v1/auth/verify-email so the user sees confirmation in-app.
    return _render_account_page(request, "verify-email.html")


@router.get("/dashboard")
async def dashboard_page(request: Request):
    return _render_account_page(request, "dashboard.html")


@router.get("/account-deleted")
async def account_deleted_page(request: Request):
    # Post-deletion landing page (PR-D): the dashboard "Delete account"
    # flow redirects here after a 204. Not in the nav, not in the sitemap
    # — there is nothing here to crawl.
    return _render_account_page(request, "account_deleted.html")


@router.get("/cancel")
async def cancel_page(request: Request):
    # § 312k BGB "Kündigungsbutton" — the footer link "Cancel contracts here"
    # lands here, and the law only applies where contracts can be concluded
    # online, i.e. Stripe is configured. Without it the page 404s (same shape
    # as /pricing) so a self-host never links or serves a dead cancellation
    # form. Deliberately absent from the sitemap (seo.py): a legal entry point,
    # not landing content. ``contact_email`` feeds the "or send it by email"
    # fallback in the form's error messages (never a dead end).
    # ``minimal_chrome``: BGH I ZR 200/25 — this confirmation page must not
    # carry the site's offer or navigation links, so base.html renders only the
    # logo, language switcher and the © line + Legal group (Impressum/Privacy
    # stay reachable everywhere, DDG § 5).
    if not settings.stripe_secret_key:
        return _not_found(request)
    return _render(
        request,
        "cancel.html",
        contact_email=email_mod.operator_recipient(),
        minimal_chrome=True,
    )


@router.get("/pricing")
async def pricing_page(request: Request):
    # Self-host default: no commercial pricing surface at all.
    if not settings.pricing_page_enabled:
        return _not_found(request)
    locale = getattr(request.state, "locale", settings.lang_default)
    return _render(
        request,
        "pricing.html",
        anon_plan=pricing_mod.anonymous_plan(locale),
        plans={p.tier: p for p in pricing_mod.saas_plans(locale)},
        compliance_plans=pricing_mod.compliance_plans(locale),
        saas_prices_configured=pricing_mod.saas_prices_configured(),
    )


@router.get("/enterprise")
async def enterprise_page(request: Request):
    # Same gating as /pricing — the Compliance-Edition landing page is part
    # of the commercial-offer surface and a self-host deployment shouldn't
    # advertise the upstream enterprise@filemorph.io contact as if it were
    # their own. Operators forking the commercial offer rewrite both pages.
    if not settings.pricing_page_enabled:
        return _not_found(request)
    locale = getattr(request.state, "locale", settings.lang_default)
    return _render(
        request,
        "enterprise.html",
        compliance_plans=pricing_mod.compliance_plans(locale),
    )


@router.get("/redact")
async def redact_page(request: Request):
    # Commercial EE add-on: a build without ai_operations_enabled serves no
    # redaction surface at all (the API 503s too) — same gating shape as /pricing.
    # The catalogue entry carries that gate, so it is the one switch here.
    page = catalog.get("/redact")
    if page is None:
        return _not_found(request)
    locale = normalize_locale(getattr(request.state, "locale", settings.lang_default))
    return _render(
        request,
        "redact.html",
        content=get_redact_content(locale),
        crumb=page.label[locale],
        ai_credit_cost=settings.ai_credit_cost_redact,
        ai_eligible_tiers=settings.ai_eligible_tiers_list,
    )


@router.get("/pdf/{tool}")
async def pdf_tool_page(request: Request, tool: str):
    # Ungated core OSS feature (unlike /redact's commercial gating) — split /
    # extract / compress ride the same free, no-account Convert/Compress
    # posture. The page catalogue is the route whitelist: an unknown tool
    # (e.g. /pdf/rotate) 404s instead of rendering a hollow page.
    locale = normalize_locale(getattr(request.state, "locale", settings.lang_default))
    page = catalog.get(f"/pdf/{tool}")
    content = get_pdf_tool_content(tool, locale) if page else None
    if content is None:
        return _not_found(request)
    return _render(
        request,
        "pdf_tool.html",
        content=content,
        crumb=page.label[locale],
        related=_related(page.related, locale),
        tool=tool,
        pdf_accept=accept_attr("pdf"),
        # /pdf/insert's second file: what the route takes.
        insert_accept=",".join(f".{ext}" for ext in INSERT_FORMATS),
    )


@router.get("/cockpit")
async def cockpit_page(request: Request):
    return _render_account_page(request, "cockpit.html")


@docs_router.get("/docs")
async def api_docs_page(request: Request):
    # The API explorer. FastAPI's built-in /docs (switched off in app/main.py)
    # loaded Swagger UI from a CDN and started it with an inline <script>; the
    # CSP blocks both, so the page rendered empty. This one serves the vendored
    # copy from /static/vendor/ and starts it from /static/js/api-docs.js.
    root_path = request.scope.get("root_path", "").rstrip("/")
    return _render(request, "api_docs.html", openapi_url=root_path + request.app.openapi_url)
