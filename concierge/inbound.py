"""The concierge by email.

Mail to the concierge's address reaches Resend, which tells us through a
webhook; we fetch the message, decide whether to answer, run the same agent as
the chat window and reply in the same thread.

Nothing of the conversation is kept here. Mail programs quote the earlier
messages under a reply, so the newest mail carries its own history, and the
agent reads it from there.

Every message the concierge sends carries the agent-mail headers (see
mail.agent_headers), and the rules for when an agent answers follow the same
convention: never machinery, never mailing lists, and a limit on how long two
agents can go on without a person.
"""

import base64
import hashlib
import hmac
import json
import logging
import os
import re
import threading
import time
import urllib.error
import urllib.request
from email.utils import parseaddr
from pathlib import Path

from django.conf import settings

from . import agent, mail, outreach, usage

logger = logging.getLogger(__name__)

API = "https://api.resend.com/emails/receiving/"
SIGNATURE_TOLERANCE = 5 * 60
MAX_TEXT = 15_000
MAX_THREAD = 40          # messages in one thread, after which we stop answering
MAX_AGENT_THREAD = 10    # the same, when the other side is an agent too
SENDER_RATE = 30         # mails answered per sender per day
OUR_DOMAIN = "world66.ai"


def signature_ok(headers, body, secret, now=None):
    """Check a Svix-signed webhook (Resend's), without the svix library.

    The signed text is "<id>.<timestamp>.<raw body>", signed with HMAC-SHA256
    under the base64 key after "whsec_". The header may list several
    signatures, each prefixed with its version.
    """
    msg_id = headers.get("svix-id") or headers.get("webhook-id") or ""
    stamp = headers.get("svix-timestamp") or headers.get("webhook-timestamp") or ""
    signatures = headers.get("svix-signature") or headers.get("webhook-signature") or ""
    if not (msg_id and stamp and signatures):
        return False
    try:
        if abs((now or time.time()) - int(stamp)) > SIGNATURE_TOLERANCE:
            return False
        key = base64.b64decode(secret.split("_", 1)[1] if secret.startswith("whsec_") else secret)
    except (ValueError, TypeError):
        return False
    signed = f"{msg_id}.{stamp}.".encode() + body
    expected = base64.b64encode(hmac.new(key, signed, hashlib.sha256).digest()).decode()
    return any(
        hmac.compare_digest(candidate.split(",", 1)[-1], expected)
        for candidate in signatures.split()
    )


def _seen(email_id):
    """True if this message was already taken. Webhooks are delivered at least once."""
    folder = Path(settings.CONCIERGE_DATA_DIR) / "inbound"
    folder.mkdir(parents=True, exist_ok=True)
    try:
        os.close(os.open(folder / re.sub(r"[^A-Za-z0-9-]", "", email_id), os.O_CREAT | os.O_EXCL))
    except FileExistsError:
        return True
    return False


def fetch(email_id):
    request = urllib.request.Request(
        API + email_id,
        headers={"Authorization": f"Bearer {mail.api_key()}", "User-Agent": mail.USER_AGENT},
    )
    with urllib.request.urlopen(request, timeout=mail.TIMEOUT) as response:
        return json.loads(response.read().decode("utf-8"))


def _header(message, name):
    value = (message.get("headers") or {}).get(name)
    if isinstance(value, list):
        return " ".join(str(v) for v in value)
    return str(value or "")


def _references(message):
    value = (message.get("headers") or {}).get("references")
    if isinstance(value, list):
        return [str(v) for v in value]
    return str(value or "").split()


def our_address():
    return parseaddr(mail.from_address())[1].lower()


def refusal(message):
    """Why this message gets no answer, or "" when it does."""
    sender = parseaddr(message.get("from") or "")[1].lower()
    addressed = [a.lower() for a in (message.get("to") or []) + (message.get("received_for") or [])]
    if our_address() not in addressed:
        return "not addressed to the concierge"
    if not sender or sender.endswith("@" + OUR_DOMAIN):
        return "from ourselves"
    if (message.get("authentication") or {}).get("dmarc") != "pass":
        # Without DMARC we cannot know the sender is real, and answering a
        # forged address sends our mail to someone who never wrote.
        return "sender not verified"
    if _header(message, "list-id") or re.match(r"(bulk|list|junk)", _header(message, "precedence"), re.I):
        return "mailing list"
    from_agent = bool(_header(message, "agent"))
    auto = _header(message, "auto-submitted").strip().lower()
    if auto and auto != "no" and not from_agent:
        return "automated"
    thread = len(_references(message)) + 1
    if thread > (MAX_AGENT_THREAD if from_agent else MAX_THREAD):
        return "thread too long"
    return ""


def _text(message):
    """What the agent reads. The subject is part of the question: people put
    'Seven days in Suriname' there and 'Can you suggest two tours?' below."""
    text = message.get("text") or re.sub(r"<[^>]+>", " ", message.get("html") or "")
    subject = str(message.get("subject") or "").strip()
    return (f"Subject: {subject}\n\n" if subject else "") + text.strip()[:MAX_TEXT]


def compose(message, text, extras):
    """The reply: the agent's text, and the link to send a drafted enquiry."""
    body = [text.strip()]
    draft = extras.get("draft")
    if draft:
        sender_name, sender = parseaddr(message.get("from") or "")
        traveller = {"name": sender_name or sender.split("@")[0], "email": sender}
        token = outreach.sign_confirmation({
            "draft": outreach.load_draft(draft["token"]), "traveller": traveller,
        })
        names = ", ".join(p["title"] for p in draft.get("providers") or [])
        body += [
            "",
            f"Your enquiry to {names} is ready. Read it and send it here:",
            f"{settings.CONCIERGE_SITE_URL}/concierge/confirm/{token}",
            "The link works for a day. Operators reply to you directly.",
        ]
    body += ["", "--", agent.DISCLOSURE]
    subject = message.get("subject") or "Your question"
    if not subject.lower().startswith("re:"):
        subject = "Re: " + subject
    return subject, "\n".join(body)


def handle(email_id):
    """Answer one received message, or record why not."""
    message = fetch(email_id)
    reason = refusal(message)
    if not reason and usage.over_budget():
        reason = "over budget"
    sender = parseaddr(message.get("from") or "")[1].lower()
    if not reason:
        from .views import _rate_limited
        if _rate_limited(f"concierge-mail:{sender}", SENDER_RATE, 60 * 60 * 24):
            reason = "sender over limit"
    if reason:
        usage.record("mail_ignored", reason=reason)
        return reason

    model = settings.CONCIERGE_MODEL
    turn = len(_references(message)) // 2 + 1
    started = time.monotonic()
    try:
        text, extras = agent.reply([{"role": "user", "content": _text(message)}], channel="mail")
    except Exception:
        logger.exception("concierge mail: the agent failed")
        usage.record_turn(model, turn, started, channel="mail")
        return "agent failed"
    usage.record_turn(model, turn, started, extras, channel="mail")
    if not text.strip():
        usage.record("mail_ignored", reason="empty reply")
        return "empty reply"

    subject, body = compose(message, text, extras)
    message_id = message.get("message_id") or ""
    references = " ".join(_references(message) + [message_id]).strip()
    headers = mail.agent_headers(replied=True)
    if message_id:
        headers.update({"In-Reply-To": message_id, "References": references})
    mail.send(sender, subject, body, headers=headers)
    return ""


def handle_later(email_id):
    """Answer in the background, once per message."""
    if _seen(email_id):
        return

    def run():
        try:
            handle(email_id)
        except Exception:
            logger.exception("concierge mail: could not handle %s", email_id)

    threading.Thread(target=run, daemon=True).start()
