import json
import os
import secrets
import time

from django.conf import settings
from django.core import signing
from django.core.cache import caches
from django.http import Http404, JsonResponse
from django.shortcuts import redirect, render
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from guide import github
from guide.models import load_page

from . import agent, inbound, mail, outreach, usage
from .preview import COOKIE_MAX_AGE, COOKIE_NAME, is_enabled, make_token, preview_key

MAX_MESSAGES = 40
MAX_MESSAGE_CHARS = 2000
CHAT_RATE = 60          # turns
CHAT_WINDOW = 60 * 60   # per hour, per address

# Enquiries reach real businesses, so they are counted far more tightly than
# chat turns, and against the address as well as the caller.
ENQUIRY_RATE = 5
ENQUIRY_WINDOW = 60 * 60 * 24


def _client_ip(request):
    """The visitor's address, as Cloudflare reports it.

    Everything reaches us through Cloudflare, so REMOTE_ADDR is one of its
    servers, shared by many visitors. Not X-Forwarded-For: a client can send
    whatever it likes in that header. Someone reaching this server without
    going through Cloudflare could also forge this one; the daily budget is
    what stops that from costing anything much.
    """
    return request.META.get("HTTP_CF_CONNECTING_IP") or request.META.get("REMOTE_ADDR", "")


def _rate_limited(key, limit=CHAT_RATE, window=CHAT_WINDOW):
    """Count a call against the current window, shared by all server processes."""
    cache = caches["concierge"]
    bucket = f"{key}:{int(time.time() // window)}"
    count = cache.get(bucket, 0) + 1
    cache.set(bucket, count, window)
    return count > limit


def preview(request):
    """The hidden unlock page: /concierge/preview?key=…

    Wrong key, or no key configured, and this page does not exist as far as
    the visitor can tell.
    """
    key = preview_key()
    if not key:
        raise Http404
    if request.GET.get("off"):
        response = redirect("/")
        response.delete_cookie(COOKIE_NAME)
        return response
    if is_enabled(request):
        return render(request, "concierge/preview.html", {"disclosure": agent.DISCLOSURE})
    if not secrets.compare_digest(request.GET.get("key", ""), key):
        raise Http404
    response = redirect("/concierge/preview")
    response.set_cookie(
        COOKIE_NAME, make_token(),
        max_age=COOKIE_MAX_AGE, samesite="Lax", secure=request.is_secure(), httponly=True,
    )
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@csrf_exempt
@require_POST
def mail_inbound(request):
    """Resend's webhook for mail to the concierge's address.

    Answering takes as long as a chat turn, longer than a webhook should wait,
    so this only checks the signature and hands the message on.
    """
    secret = (settings.RESEND_WEBHOOK_SECRET or "").strip()
    if not secret:
        raise Http404
    if not inbound.signature_ok(request.headers, request.body, secret):
        return JsonResponse({"error": "bad signature"}, status=401)
    try:
        event = json.loads(request.body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return JsonResponse({"error": "malformed"}, status=400)
    email_id = str((event.get("data") or {}).get("email_id") or "")
    if event.get("type") == "email.received" and email_id:
        inbound.handle_later(email_id)
    return JsonResponse({"ok": True})


def stats(request):
    """/concierge/stats?key=…: the numbers, for whoever holds the key."""
    key = (settings.CONCIERGE_STATS_KEY or "").strip()
    if not key or not secrets.compare_digest(request.GET.get("key", ""), key):
        raise Http404
    response = render(request, "concierge/stats.html", usage.summary())
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@require_POST
def chat(request):
    # The gate is on the endpoint too, not only on the markup: without this it
    # is an open door to a metered model.
    if not is_enabled(request):
        raise Http404
    if not agent.is_configured():
        return JsonResponse(
            {"error": "The concierge is not configured on this server."}, status=503
        )
    if usage.over_budget():
        usage.record("capped")
        return JsonResponse(
            {"error": "The concierge has had a busy day. Please try again tomorrow."},
            status=503,
        )
    if _rate_limited(f"concierge-chat:{_client_ip(request)}"):
        usage.record("limited")
        return JsonResponse(
            {"error": "That is a lot of questions for one hour — try again later."},
            status=429,
        )

    try:
        payload = json.loads(request.body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return JsonResponse({"error": "Malformed request."}, status=400)

    history = []
    for item in (payload.get("messages") or [])[-MAX_MESSAGES:]:
        if not isinstance(item, dict):
            continue
        role = item.get("role")
        content = str(item.get("content") or "")[:MAX_MESSAGE_CHARS]
        if role in ("user", "assistant") and content.strip():
            history.append({"role": role, "content": content})
    if not history or history[-1]["role"] != "user":
        return JsonResponse({"error": "Nothing to reply to."}, status=400)

    path = str(payload.get("path") or "")[:200]
    turn = sum(1 for item in history if item["role"] == "user")
    # The browser sends the path, so only a real page gets written down.
    logged_path = agent._clean_path(path) if turn == 1 and path else ""
    if logged_path and not load_page(logged_path):
        logged_path = ""
    model = settings.CONCIERGE_MODEL
    started = time.monotonic()
    try:
        text, extras = agent.reply(history, path)
    except Exception:
        usage.record_turn(model, turn, started)
        return JsonResponse(
            {"error": "The concierge could not answer just now. Please try again."},
            status=502,
        )
    usage.record_turn(model, turn, started, extras, path=logged_path)
    return JsonResponse({
        "reply": text,
        "brief": extras.get("brief"),
        "draft": extras.get("draft"),
    })


@require_POST
def enquiry(request):
    """Take the traveller's details and email them a confirmation link.

    This is as far as an unverified address gets. Everything the operator will
    read is already fixed in the signed draft; all this step adds is who is
    asking and where the replies should go.
    """
    if not is_enabled(request):
        raise Http404
    if not mail.is_configured():
        return JsonResponse(
            {"error": "Sending is not configured on this server."}, status=503
        )

    try:
        payload = json.loads(request.body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return JsonResponse({"error": "Malformed request."}, status=400)

    # A field no human sees and no human fills in.
    if str(payload.get("website") or "").strip():
        return JsonResponse({"ok": True, "message": "Check your inbox."})

    draft = outreach.load_draft(payload.get("token"))
    if not draft:
        return JsonResponse(
            {"error": "That draft has expired. Ask the concierge to write it again."},
            status=400,
        )

    name = str(payload.get("name") or "").strip()[:outreach.MAX_NAME]
    email = str(payload.get("email") or "").strip()[:200]
    if not name or not outreach.valid_email(email):
        return JsonResponse({"error": "We need your name and a valid email address."}, status=400)

    if _rate_limited(f"concierge-enq-ip:{_client_ip(request)}", ENQUIRY_RATE, ENQUIRY_WINDOW):
        return JsonResponse(
            {"error": "That is a lot of enquiries for one day. Try again tomorrow."},
            status=429,
        )
    if _rate_limited(f"concierge-enq-to:{email.lower()}", ENQUIRY_RATE, ENQUIRY_WINDOW):
        return JsonResponse(
            {"error": "That is a lot of enquiries for one day. Try again tomorrow."},
            status=429,
        )

    providers, _ = outreach.resolve_providers(draft.get("providers"))
    if not providers:
        return JsonResponse(
            {"error": "Those operators can no longer be reached by email."}, status=400
        )

    traveller = {"name": name, "email": email}
    token = outreach.sign_confirmation({"draft": draft, "traveller": traveller})
    confirm_url = request.build_absolute_uri(f"/concierge/confirm/{token}")
    subject, body = outreach.build_confirmation(draft, providers, traveller, confirm_url)
    # The same approval as the concierge offers by mail: a client that knows
    # agent actions shows a button, and replying "send" works anywhere.
    label = ("Send the enquiry to " + ", ".join(p.title for p in providers)).replace('"', "'")
    ident = inbound.offer(outreach.confirmation_id(token), token, email.lower(), label)
    headers = mail.agent_headers()
    headers["Agent-Action-Offer"] = f'id={ident}; label="{label}"; reply=send'
    if not mail.send(email, subject, body, headers=headers):
        return JsonResponse(
            {"error": "We could not send the confirmation. Please try again."}, status=502
        )

    usage.record("enquiry", providers=len(providers))
    return JsonResponse({
        "ok": True,
        "message": (
            f"Sent a confirmation to {email}. Open it and confirm, and your "
            f"enquiry goes to {len(providers)} operator"
            f"{'s' if len(providers) != 1 else ''}."
        ),
    })


def confirm(request, token):
    """The link from the traveller's inbox.

    A GET only shows what is about to happen: mail clients and scanners follow
    links on their own, and a fetch by a spam filter must not send anything.
    The POST behind the button is what releases it.
    """
    payload = outreach.load_confirmation(token)
    if not payload:
        return render(request, "concierge/confirm.html",
                      {"expired": True}, status=400)

    draft = payload.get("draft") or {}
    traveller = payload.get("traveller") or {}
    providers, dropped = outreach.resolve_providers(draft.get("providers"))
    context = {
        "token": token,
        "draft": draft,
        "traveller": traveller,
        "providers": providers,
        "dropped": dropped,
    }

    if request.method != "POST":
        sent_paths = outreach.sent_provider_paths(token)
        context["providers"] = [p for p in providers if p.path not in sent_paths]
        context["already"] = bool(providers) and not context["providers"]
        return render(request, "concierge/confirm.html", context)

    if not providers:
        context["dropped"] = dropped or ["those operators can no longer be reached"]
        return render(request, "concierge/confirm.html", context, status=400)
    if not mail.is_configured():
        return render(request, "concierge/confirm.html",
                      dict(context, failed=True), status=503)

    base_url = request.build_absolute_uri("/").rstrip("/")
    sent, providers, already = deliver(token, payload, base_url)
    if already:
        context["already"] = True
        return render(request, "concierge/confirm.html", context)

    return render(request, "concierge/sent.html", {
        "sent": sent,
        "failed": [p for p in providers if p not in sent],
        "traveller": traveller,
    })


def deliver(token, payload, base_url):
    """Send a confirmed enquiry to every operator that has not had it yet.

    Returns (sent, attempted, already): the operators it reached, the ones it
    tried, and whether all of them had already been sent this enquiry. Used by
    the confirm page and by an approval that arrives by mail.
    """
    draft = payload.get("draft") or {}
    traveller = payload.get("traveller") or {}
    providers, _ = outreach.resolve_providers(draft.get("providers"))
    sent = []
    with outreach.locked_ledger() as ledger:
        sent_paths = outreach.sent_provider_paths(token, ledger)
        providers = [p for p in providers if p.path not in sent_paths]
        if not providers:
            return [], [], True
        for provider in providers:
            page_url = f"{base_url}/{provider.path}"
            optout_token = signing.dumps(provider.path, salt=outreach.OPTOUT_SALT)
            optout_url = f"{base_url}/concierge/no-enquiries/{optout_token}"
            subject, body = outreach.build_enquiry(
                provider, draft, traveller, page_url, optout_url
            )
            # For testing: every operator enquiry goes to this address instead.
            redirect = os.environ.get("CONCIERGE_ENQUIRY_REDIRECT", "").strip()
            message_id = mail.send(
                redirect or outreach.provider_email(provider), subject, body,
                reply_to=traveller.get("email", ""),
                headers=mail.agent_headers(on_behalf_of=traveller.get("email", "")),
            )
            outreach.record(
                outreach.ledger_entry(provider, traveller, draft, token, message_id),
                ledger,
            )
            if message_id:
                sent.append(provider)
    usage.record("sent", providers=len(sent))
    return sent, providers, False


def no_enquiries(request, token):
    """An operator asking not to be written to again.

    There is nowhere on this server to remember that — the content is the
    database and it lives in git — so this files an issue against the repo and
    a person sets `no_enquiries` on the page.
    """
    try:
        path = signing.loads(token, salt=outreach.OPTOUT_SALT, max_age=60 * 60 * 24 * 365)
    except signing.BadSignature:
        raise Http404
    page = load_page(path)
    if not page:
        raise Http404

    filed = False
    if request.method == "POST":
        # The ledger write is what we can promise: it is a local file and it
        # does not depend on GitHub being reachable or a token being present.
        outreach.record_optout(page, issue_url=_file_optout_issue(page))
        filed = True

    return render(request, "concierge/no_enquiries.html", {"page": page, "filed": filed})


def _file_optout_issue(page):
    """Raise an issue so a person sets the flag. Best effort.

    `create_issue` arrives with the picks work and may not be present on every
    deploy, and the call needs a token with issue scope. Neither is something
    an operator asking to be left alone should have to care about, so a
    failure here is recorded rather than shown.
    """
    create = getattr(github, "create_issue", None)
    if create is None:
        return ""
    try:
        return create(
            f"No enquiries: {page.title}",
            f"{page.title} (`{page.path}`) asked not to receive concierge "
            f"enquiries.\n\nSet `no_enquiries: true` in the frontmatter of "
            f"`content/{page.path}.md`.",
            labels=("concierge",),
        )
    except Exception:
        return ""
