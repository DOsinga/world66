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
from datetime import datetime, timezone
import urllib.error
import urllib.request
from email.utils import parseaddr
from pathlib import Path

from django.conf import settings

from . import agent, languages, mail, outreach, usage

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
    """The message ids this mail refers to, oldest first.

    Read as <...> tokens wherever they appear, because clients write the field
    in more ways than they should (one wrote a JSON list inside the brackets).
    """
    headers = message.get("headers") or {}
    raw = [headers.get("references"), headers.get("in-reply-to")]
    text = " ".join(" ".join(map(str, v)) if isinstance(v, list) else str(v or "") for v in raw)
    seen, ids = set(), []
    for token in re.findall(r"<([^<>\s\"\[\],]+@[^<>\s\"\[\],]+)>", text):
        if token not in seen:
            seen.add(token)
            ids.append(f"<{token}>")
    return ids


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


def _list(url):
    rows, after = [], None
    for _ in range(20):
        request = urllib.request.Request(
            f"{url}?limit=100" + (f"&after={after}" if after else ""),
            headers={"Authorization": f"Bearer {mail.api_key()}", "User-Agent": mail.USER_AGENT},
        )
        with urllib.request.urlopen(request, timeout=mail.TIMEOUT) as response:
            page = json.loads(response.read().decode("utf-8"))
        rows += page.get("data", [])
        if not page.get("has_more") or not page.get("data"):
            break
        after = page["data"][-1]["id"]
    return rows


def _our_text(text):
    """Our earlier reply, without the enquiry we attached and the footer."""
    return re.split(r"\n(?:The enquiry, to |--\n)", text or "", maxsplit=1)[0].strip()


def history(message):
    """The conversation so far, rebuilt from Resend, plus this message.

    Not every client quotes the earlier mail under a reply (Meelboek, like a
    chat, does not), so the thread is read back from Resend by the ids in
    References. Resend keeps mail for a few weeks, which is longer than a
    conversation about a trip needs; when it has forgotten, the agent reads
    whatever the mail itself quotes. Nothing is stored here.
    """
    turns = []
    refs = set(_references(message))
    if refs and mail.api_key():
        try:
            received = {r.get("message_id"): ("user", API + r["id"])
                        for r in _list(API.rstrip("/"))}
            sent = {r.get("message_id"): ("assistant", "https://api.resend.com/emails/" + r["id"])
                    for r in _list("https://api.resend.com/emails")
                    if our_address() in (r.get("from") or "").lower()}
            known = {**received, **sent}
            for ref in _references(message):
                if ref not in known:
                    continue
                role, url = known[ref]
                request = urllib.request.Request(url, headers={
                    "Authorization": f"Bearer {mail.api_key()}", "User-Agent": mail.USER_AGENT})
                with urllib.request.urlopen(request, timeout=mail.TIMEOUT) as response:
                    earlier = json.loads(response.read().decode("utf-8"))
                text = _our_text(earlier.get("text")) if role == "assistant" else _text(earlier, quoted=False)
                if text:
                    turns.append({"role": role, "content": text})
        except (urllib.error.URLError, ValueError, KeyError, OSError):
            logger.exception("concierge mail: could not read the thread back")
            turns = []
    turns.append({"role": "user", "content": _text(message, quoted=not turns)})
    # The API wants turns to alternate and to start with the traveller.
    merged = []
    for turn in turns:
        if merged and merged[-1]["role"] == turn["role"]:
            merged[-1]["content"] += "\n\n" + turn["content"]
        else:
            merged.append(dict(turn))
    while merged and merged[0]["role"] != "user":
        merged.pop(0)
    return merged


def _text(message, quoted=True):
    """What the agent reads. The subject is part of the question: people put
    'Seven days in Suriname' there and 'Can you suggest two tours?' below."""
    text = (message.get("text") or re.sub(r"<[^>]+>", " ", message.get("html") or "")
            if quoted else new_text(message))
    text = re.split(r"\n-- \n", text, maxsplit=1)[0]  # a signature
    subject = str(message.get("subject") or "").strip()
    if subject.lower().startswith("re:"):
        subject = ""
    return (f"Subject: {subject}\n\n" if subject else "") + text.strip()[:MAX_TEXT]


# Words that approve an offered action, as the first line of a reply.
APPROVE = re.compile(
    r"^(send|send it|yes,? send( it)?|verstuur|versturen|verstuur maar|stuur maar|"
    r"ja,? verstuur( maar)?|ja,? stuur( maar)?|envoyer|enviar|senden)[.!]*$",
    re.I,
)
QUOTE_START = re.compile(
    r"^(>|On .{3,200}wrote:|Op .{3,200}schreef|El .{3,200}escribió:|Am .{3,200}schrieb|"
    r"-----Original|From: |Van: |De: )"
)
ACTION_MAX_AGE = 60 * 60 * 24


def action_id(message_id):
    """Short, stable id for the action offered in reply to `message_id`.

    The person's reply quotes their own earlier message in References, so the
    same id is found again without anything to look up but this.
    """
    return hashlib.sha256(message_id.encode()).hexdigest()[:16]


def _actions():
    folder = Path(settings.CONCIERGE_DATA_DIR) / "actions"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def offer(message_id, token, sender, label, lang="en"):
    """Remember what approving will do, for a day. Returns the offer's id."""
    folder = _actions()
    now = time.time()
    for old in folder.glob("*.json"):
        if now - old.stat().st_mtime > ACTION_MAX_AGE:
            old.unlink(missing_ok=True)
    ident = action_id(message_id)
    (folder / f"{ident}.json").write_text(
        json.dumps({"token": token, "sender": sender, "label": label, "lang": lang}),
        encoding="utf-8")
    return ident


def _pending(message, sender):
    """The action this reply can approve, as (id, record), or (None, None)."""
    wanted = [_header(message, "agent-action").strip()]
    wanted += [action_id(ref) for ref in _references(message)]
    for ident in wanted:
        if not re.fullmatch(r"[0-9a-f]{16}", ident or ""):
            continue
        path = _actions() / f"{ident}.json"
        if not path.exists() or time.time() - path.stat().st_mtime > ACTION_MAX_AGE:
            continue
        record = json.loads(path.read_text(encoding="utf-8"))
        if record.get("sender") == sender:
            return ident, record
    # A reply to the confirmation mail from the website: we did not write its
    # Message-ID ourselves, so References cannot find it. One open offer for
    # this person is unambiguous; with several, we ask rather than guess.
    open_offers = []
    for path in _actions().glob("*.json"):
        if time.time() - path.stat().st_mtime > ACTION_MAX_AGE:
            continue
        record = json.loads(path.read_text(encoding="utf-8"))
        if record.get("sender") == sender:
            open_offers.append((path.stem, record))
    if len(open_offers) == 1:
        return open_offers[0]
    return None, None


def new_text(message):
    """What the person wrote this time, without the quoted conversation below."""
    text = message.get("text") or re.sub(r"<[^>]+>", " ", message.get("html") or "")
    lines = []
    for line in text.splitlines():
        if QUOTE_START.match(line.strip()):
            break
        lines.append(line)
    return "\n".join(lines).strip()


def approves(message):
    if _header(message, "agent-action").strip():
        return True
    first = next((l.strip() for l in new_text(message).splitlines() if l.strip()), "")
    return bool(APPROVE.match(first))


def _subject(message):
    subject = message.get("subject") or "Your question"
    return subject if subject.lower().startswith("re:") else "Re: " + subject


def split_language(text):
    """The model's reply starts with 'lang: xx'. Returns (code, text without it)."""
    match = re.match(r"\s*lang:\s*([a-z]{2})\b[^\n]*\n?", text or "", re.I)
    if not match:
        return "en", (text or "").strip()
    return match.group(1).lower(), text[match.end():].strip()


def compose(message, text, extras):
    """The reply: the agent's text, and a drafted enquiry with how to approve it.

    Returns (subject, body, extra headers). The lines we add are in the
    traveller's language; the enquiry is in English and the operators' own.
    """
    lang, text = split_language(text)
    t = languages.traveller_text(lang)
    body, headers = [text], {}
    draft = extras.get("draft")
    if draft:
        sender_name, sender = parseaddr(message.get("from") or "")
        traveller = {"name": sender_name or sender.split("@")[0], "email": sender.lower()}
        signed = outreach.load_draft(draft["token"])
        token = outreach.sign_confirmation({"draft": signed, "traveller": traveller})
        names = ", ".join(p["title"] for p in draft.get("providers") or [])
        label = f"Send the enquiry to {names}".replace('"', "'")
        ident = offer(message.get("message_id") or "", token, sender.lower(), label, lang)
        headers["Agent-Action-Offer"] = f'id={ident}; label="{label}"; reply=send'
        body += ["", t["enquiry"].format(names=names), "",
                 f"Subject: {signed.get('subject', '')}", "", signed.get("message", "")]
        if signed.get("message_local"):
            body += ["", signed["message_local"]]
        body += ["", t["approve"]]
    body += ["", "--", t["disclosure"]]
    return _subject(message), "\n".join(body), headers


def _reply(message, sender, body, extra=None):
    message_id = message.get("message_id") or ""
    headers = mail.agent_headers(replied=True)
    if message_id:
        headers.update({
            "In-Reply-To": message_id,
            "References": " ".join(_references(message) + [message_id]).strip(),
        })
    headers.update(extra or {})
    mail.send(sender, _subject(message), body, headers=headers)


def carry_out(message, sender):
    """An approval by mail: send the enquiry, and say so. No model involved."""
    from .views import deliver
    ident, record = _pending(message, sender)
    t = languages.traveller_text((record or {}).get("lang", "en"))
    footer = "\n\n--\n" + t["disclosure"]
    if not record:
        _reply(message, sender, t["closed"] + footer)
        return "approval without an open offer"
    payload = outreach.load_confirmation(record["token"])
    if not payload:
        _reply(message, sender, t["closed"] + footer)
        return "approval of an expired enquiry"
    sent, attempted, already = deliver(record["token"], payload, settings.CONCIERGE_SITE_URL)
    (_actions() / f"{ident}.json").unlink(missing_ok=True)
    if already:
        text = t["already"]
    elif sent:
        text = t["sent"].format(names=", ".join(p.title for p in sent))
        failed = [p.title for p in attempted if p not in sent]
        if failed:
            text += " " + t["failed"].format(names=", ".join(failed))
    else:
        text = t["retry"]
    _reply(message, sender, text + footer)
    return ""


def handle(email_id):
    """Answer one received message, or record why not."""
    message = fetch(email_id)
    reason = refusal(message)
    sender = parseaddr(message.get("from") or "")[1].lower()
    if not reason:
        from .views import _rate_limited
        if _rate_limited(f"concierge-mail:{sender}", SENDER_RATE, 60 * 60 * 24):
            reason = "sender over limit"
    # An approval costs no model call, so the budget does not hold it up.
    if not reason and approves(message):
        return carry_out(message, sender)
    if not reason and usage.over_budget():
        reason = "over budget"
    if reason:
        usage.record("mail_ignored", reason=reason)
        return reason

    model = settings.CONCIERGE_MODEL
    turn = len(_references(message)) // 2 + 1
    started = time.monotonic()
    try:
        text, extras = agent.reply(history(message), channel="mail")
    except Exception:
        logger.exception("concierge mail: the agent failed")
        usage.record_turn(model, turn, started, channel="mail")
        return "agent failed"
    usage.record_turn(model, turn, started, extras, channel="mail")
    if not text.strip():
        usage.record("mail_ignored", reason="empty reply")
        return "empty reply"

    _, body, extra = compose(message, text, extras)
    _reply(message, sender, body, extra)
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
