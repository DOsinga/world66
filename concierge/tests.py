import json
import re
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from django.test import RequestFactory, SimpleTestCase, override_settings

from concierge import agent, inbound, mail, outreach, usage, views
from concierge.preview import COOKIE_NAME, make_token
from guide.models import load_page

CITY = "/northamerica/nicaragua/granada"
COUNTRY = "/northamerica/nicaragua"


def unlocked(test):
    test.client.cookies[COOKIE_NAME] = make_token()


@override_settings(CONCIERGE_PREVIEW_KEY="open-sesame")
class PreviewToggleTest(SimpleTestCase):
    def test_the_unlock_page_needs_the_key(self):
        self.assertEqual(self.client.get("/concierge/preview").status_code, 404)
        self.assertEqual(self.client.get("/concierge/preview?key=guess").status_code, 404)

        response = self.client.get("/concierge/preview?key=open-sesame")

        self.assertRedirects(response, "/concierge/preview", fetch_redirect_response=False)
        self.assertIn(COOKIE_NAME, response.cookies)
        self.assertEqual(response.headers["Referrer-Policy"], "no-referrer")
        self.assertEqual(self.client.get("/concierge/preview").status_code, 200)

    def test_an_ordinary_visitor_never_receives_the_overlay(self):
        response = self.client.get(CITY)

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "concierge-panel")
        self.assertNotContains(response, "Plan &amp; book")

    def test_a_previewer_sees_it(self):
        unlocked(self)

        response = self.client.get(CITY)

        self.assertContains(response, "Plan &amp; book")
        self.assertContains(response, "concierge.js")

    def test_a_forged_cookie_does_not_unlock_it(self):
        self.client.cookies[COOKIE_NAME] = "on"

        self.assertNotContains(self.client.get(CITY), "Plan &amp; book")


@override_settings(CONCIERGE_PREVIEW_KEY="open-sesame")
class WhereTheButtonAppearsTest(SimpleTestCase):
    def setUp(self):
        unlocked(self)

    def test_it_is_on_destinations_poi_lists_and_pois(self):
        for path in (CITY,
                     CITY + "/eating_out",
                     "/northamerica/nicaragua/isla_ometepe"):
            with self.subTest(path=path):
                self.assertContains(self.client.get(path), "Plan &amp; book")

    def test_it_is_not_on_countries_continents_or_the_home_page(self):
        for path in (COUNTRY, "/northamerica", "/"):
            with self.subTest(path=path):
                self.assertNotContains(self.client.get(path), "Plan &amp; book")


@override_settings(CONCIERGE_PREVIEW_KEY="open-sesame")
class ChatEndpointTest(SimpleTestCase):
    def post(self, **payload):
        return self.client.post(
            "/concierge/chat", json.dumps(payload), content_type="application/json"
        )

    def test_the_endpoint_is_shut_to_anyone_without_the_cookie(self):
        # Otherwise the toggle would only hide the button, and the model behind
        # it would be free for anyone who knew the URL.
        response = self.post(messages=[{"role": "user", "content": "hello"}])

        self.assertEqual(response.status_code, 404)

    def test_an_unconfigured_server_says_so_rather_than_failing(self):
        unlocked(self)
        with mock.patch.object(agent, "is_configured", return_value=False):
            response = self.post(messages=[{"role": "user", "content": "hello"}])

        self.assertEqual(response.status_code, 503)

    def test_a_reply_carries_the_text_and_the_brief(self):
        unlocked(self)
        brief = {"destination": "Granada", "candidates": []}
        with mock.patch.object(agent, "is_configured", return_value=True), \
             mock.patch.object(agent, "reply",
                               return_value=("Two nights, then.", {"brief": brief})):
            response = self.post(
                messages=[{"role": "user", "content": "Granada in March"}], path="x"
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["reply"], "Two nights, then.")
        self.assertEqual(response.json()["brief"]["destination"], "Granada")

    def test_an_empty_or_malformed_conversation_is_refused(self):
        unlocked(self)
        with mock.patch.object(agent, "is_configured", return_value=True):
            self.assertEqual(self.post(messages=[]).status_code, 400)
            self.assertEqual(
                self.post(messages=[{"role": "assistant", "content": "hi"}]).status_code, 400
            )

    def test_a_failing_model_call_does_not_leak_its_exception(self):
        unlocked(self)
        with mock.patch.object(agent, "is_configured", return_value=True), \
             mock.patch.object(agent, "reply", side_effect=RuntimeError("api key sk-xyz")):
            response = self.post(messages=[{"role": "user", "content": "hi"}])

        self.assertEqual(response.status_code, 502)
        self.assertNotIn("sk-xyz", response.content.decode())


class RateLimitBucketTest(SimpleTestCase):
    def test_forwarded_for_does_not_choose_the_bucket(self):
        # A client picks its own X-Forwarded-For, so trusting it would let one
        # caller spread its turns over as many buckets as it likes.
        request = RequestFactory().post(
            "/concierge/chat", HTTP_X_FORWARDED_FOR="9.9.9.9", REMOTE_ADDR="10.0.0.1"
        )

        self.assertEqual(views._client_ip(request), "10.0.0.1")


    def test_cloudflare_reports_the_real_visitor(self):
        # Behind Cloudflare, REMOTE_ADDR is its server and shared by many people.
        request = RequestFactory().post(
            "/concierge/chat", HTTP_CF_CONNECTING_IP="203.0.113.7", REMOTE_ADDR="10.0.0.1"
        )

        self.assertEqual(views._client_ip(request), "203.0.113.7")

    def test_the_count_is_kept_within_a_window(self):
        limits = [views._rate_limited("test-bucket", limit=2, window=3600) for _ in range(3)]

        self.assertEqual(limits, [False, False, True])


@override_settings(CONCIERGE_STATS_KEY="stats-key", CONCIERGE_DAILY_BUDGET=1.0)
class UsageTest(SimpleTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        override = override_settings(CONCIERGE_DATA_DIR=self.tmp.name)
        override.enable()
        self.addCleanup(override.disable)
        unlocked(self)

    def post(self, reply=None, **payload):
        result = reply or ("Hello there.", {"usage": {
            "input_tokens": 1000, "output_tokens": 500, "tools": ["search_guide"],
        }})
        with mock.patch.object(agent, "is_configured", return_value=True), \
             mock.patch.object(agent, "reply", return_value=result):
            return self.client.post(
                "/concierge/chat", json.dumps(payload), content_type="application/json"
            )

    def log(self):
        files = list((Path(self.tmp.name) / "usage").glob("*.jsonl"))
        return "".join(f.read_text() for f in files)

    def test_a_turn_is_counted_and_costed(self):
        self.post(messages=[{"role": "user", "content": "hi"}])

        summary = usage.summary()
        self.assertEqual(summary["totals"]["conversations"], 1)
        self.assertEqual(summary["totals"]["turns"], 1)
        self.assertAlmostEqual(summary["totals"]["cost"], 0.007)

    def test_a_later_message_is_not_a_new_conversation(self):
        self.post(messages=[
            {"role": "user", "content": "hi"},
            {"role": "assistant", "content": "hello"},
            {"role": "user", "content": "more"},
        ])

        totals = usage.summary()["totals"]
        self.assertEqual((totals["conversations"], totals["turns"]), (0, 1))

    def test_nothing_anybody_typed_is_written_down(self):
        self.post(messages=[{"role": "user", "content": "I am Jane, jane@example.com"}],
                  path="not a real page Jane")

        self.assertNotIn("Jane", self.log())
        self.assertNotIn("jane@", self.log())

    def test_the_chat_closes_once_the_days_budget_is_spent(self):
        usage.record("turn", status="ok", turn=1, cost=1.5)

        response = self.post(messages=[{"role": "user", "content": "hi"}])

        self.assertEqual(response.status_code, 503)
        self.assertEqual(usage.summary()["totals"]["capped"], 1)

    def test_a_failed_call_counts_as_an_error(self):
        with mock.patch.object(agent, "is_configured", return_value=True), \
             mock.patch.object(agent, "reply", side_effect=RuntimeError("boom")):
            self.client.post(
                "/concierge/chat",
                json.dumps({"messages": [{"role": "user", "content": "hi"}]}),
                content_type="application/json",
            )

        self.assertEqual(usage.summary()["totals"]["errors"], 1)

    def test_the_stats_page_needs_its_key(self):
        self.assertEqual(self.client.get("/concierge/stats").status_code, 404)
        self.assertEqual(self.client.get("/concierge/stats?key=wrong").status_code, 404)

    def test_the_stats_page_shows_the_numbers(self):
        self.post(messages=[{"role": "user", "content": "hi"}])

        response = self.client.get("/concierge/stats?key=stats-key")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Concierge usage")
        self.assertContains(response, "$0.01")


class AgentUsageTest(SimpleTestCase):
    def test_tokens_are_added_up_over_every_round(self):
        def message(content, stop_reason, input_tokens):
            return SimpleNamespace(
                content=content, stop_reason=stop_reason,
                usage=SimpleNamespace(input_tokens=input_tokens, output_tokens=10,
                                      cache_read_input_tokens=5, cache_creation_input_tokens=0),
            )
        tool = SimpleNamespace(type="tool_use", name="search_guide", id="t1", input={"q": "x"})
        text = SimpleNamespace(type="text", text="Done.")
        client = mock.Mock()
        client.messages.create.side_effect = [
            message([tool], "tool_use", 100), message([text], "end_turn", 200),
        ]
        with mock.patch("anthropic.Anthropic", return_value=client), \
             mock.patch.object(agent, "run_tool", return_value=("result", {})):
            _, extras = agent.reply([{"role": "user", "content": "hi"}])

        self.assertEqual(extras["usage"], {
            "input_tokens": 300, "output_tokens": 20, "cache_read_input_tokens": 10,
            "cache_creation_input_tokens": 0, "tools": ["search_guide"],
        })


class SearchFallbackTest(SimpleTestCase):
    def test_a_destination_is_found_by_name_when_the_index_has_nothing(self):
        with mock.patch("guide.views._search_results", return_value=[]):
            result = agent.tool_search_guide("Suriname")

        self.assertIn("southamerica/suriname", result)


class AgentLastWordTest(SimpleTestCase):
    def test_when_the_tool_rounds_run_out_it_still_answers(self):
        tool = SimpleNamespace(type="tool_use", name="search_guide", id="t", input={"query": "x"})
        busy = SimpleNamespace(content=[tool], stop_reason="tool_use",
                               usage=SimpleNamespace(input_tokens=1, output_tokens=1))
        final = SimpleNamespace(content=[SimpleNamespace(type="text", text="Here you go.")],
                                stop_reason="end_turn",
                                usage=SimpleNamespace(input_tokens=1, output_tokens=1))
        client = mock.Mock()
        client.messages.create.side_effect = [busy] * agent.MAX_TOOL_ROUNDS + [final]
        with mock.patch("anthropic.Anthropic", return_value=client), \
             mock.patch.object(agent, "run_tool", return_value=("result", {})):
            text, _ = agent.reply([{"role": "user", "content": "hi"}])

        self.assertEqual(text, "Here you go.")
        self.assertEqual(client.messages.create.call_args.kwargs["tool_choice"], {"type": "none"})


class AgentToolTest(SimpleTestCase):
    def test_a_path_cannot_climb_out_of_the_content_tree(self):
        self.assertEqual(agent._clean_path("../../etc/passwd"), "")
        self.assertEqual(agent._clean_path("/northamerica/nicaragua/"),
                         "northamerica/nicaragua")

    def test_reading_a_real_page_returns_its_text(self):
        data = json.loads(agent.tool_read_page("northamerica/nicaragua/granada"))

        self.assertEqual(data["title"], "Granada")
        self.assertTrue(data["text"])

    def test_reading_a_made_up_page_says_so(self):
        self.assertIn("No such page", agent.tool_read_page("northamerica/atlantis"))

    def test_the_brief_drops_places_that_are_not_in_the_guide(self):
        brief = agent._normalise_brief({
            "destination": "Granada",
            "interests": "walking",
            "candidates": [
                {"title": "Granada", "path": "northamerica/nicaragua/granada", "why": "base"},
                {"title": "Hotel Invented", "path": "northamerica/nicaragua/nowhere"},
            ],
        })

        self.assertEqual([c["path"] for c in brief["candidates"]],
                         ["northamerica/nicaragua/granada"])

    def test_providers_come_back_with_their_published_contacts(self):
        providers = json.loads(agent.tool_list_providers("southamerica/suriname/paramaribo"))

        self.assertTrue(providers)
        for provider in providers:
            self.assertTrue(provider["title"])
            self.assertTrue(provider["path"])
        # The details are the operator's own, as published on their page.
        self.assertTrue(any(p.get("url") or p.get("phone") or p.get("email")
                            for p in providers))

    def test_a_destination_with_no_operators_says_so_rather_than_guessing(self):
        self.assertIn("no bookable operators",
                      agent.tool_list_providers("northamerica/nicaragua/boaco"))


PROVIDER = "southamerica/suriname/paramaribo/cardy_adventures"
OTHER_PROVIDER = "southamerica/suriname/paramaribo/all_suriname_tours"
TRAVELLER = {"name": "Sam", "email": "sam@example.com"}


def a_draft(providers=(PROVIDER,)):
    return {
        "subject": "Upper Suriname River, 12-15 July, two people",
        "message": "Two of us, 12 to 15 July, hoping for two nights at a river lodge.",
        "providers": list(providers),
    }


class ResolveProvidersTest(SimpleTestCase):
    def test_it_keeps_operators_that_publish_an_address(self):
        keep, dropped = outreach.resolve_providers([PROVIDER])

        self.assertEqual([p.path for p in keep], [PROVIDER])
        self.assertEqual(dropped, [])

    def test_a_path_the_model_made_up_never_becomes_a_recipient(self):
        keep, dropped = outreach.resolve_providers(
            ["southamerica/suriname/paramaribo/invented_tours", "../../etc/passwd"]
        )

        self.assertEqual(keep, [])
        self.assertIn("not an operator", " ".join(dropped))

    def test_an_editorial_page_is_not_an_operator(self):
        keep, _ = outreach.resolve_providers(["southamerica/suriname/paramaribo"])

        self.assertEqual(keep, [])

    def test_it_never_returns_more_than_the_cap(self):
        keep, _ = outreach.resolve_providers([PROVIDER, OTHER_PROVIDER] * 8)

        self.assertLessEqual(len(keep), outreach.MAX_PROVIDERS)

    def test_an_operator_that_asked_to_be_left_alone_is_dropped(self):
        page = load_page(PROVIDER)
        page.meta["no_enquiries"] = True

        self.assertFalse(outreach.accepts_enquiries(page))

    def test_the_recipient_address_comes_from_the_page(self):
        page = load_page(PROVIDER)

        self.assertEqual(outreach.provider_email(page), page.meta["email"])


class DraftSigningTest(SimpleTestCase):
    def test_an_edited_draft_no_longer_verifies(self):
        token = outreach.sign_draft(a_draft())
        tampered = token[:-4] + "aaaa"

        self.assertIsNotNone(outreach.load_draft(token))
        self.assertIsNone(outreach.load_draft(tampered))

    def test_the_agent_signs_only_operators_it_could_resolve(self):
        card, message = agent._build_draft({
            "providers": [PROVIDER, "southamerica/suriname/paramaribo/invented_tours"],
            "subject": "Hello",
            "message": "Two of us in July.",
            "message_local": "Met z'n tweeën in juli.",
        })

        self.assertEqual([p["path"] for p in card["providers"]], [PROVIDER])
        self.assertIn("Left out", message)
        self.assertEqual(outreach.load_draft(card["token"])["providers"], [PROVIDER])

    def test_no_draft_at_all_when_nobody_can_be_reached(self):
        card, message = agent._build_draft({
            "providers": ["southamerica/suriname/paramaribo"],
            "subject": "Hello",
            "message": "Two of us in July.",
        })

        self.assertIsNone(card)
        self.assertIn("Nothing to send", message)


class EnvelopeTest(SimpleTestCase):
    def test_the_operator_is_told_why_they_are_hearing_from_us(self):
        provider = load_page(PROVIDER)
        subject, body = outreach.build_enquiry(
            provider, a_draft(), TRAVELLER,
            "https://world66.ai/" + PROVIDER, "https://world66.ai/concierge/no-enquiries/x",
        )

        self.assertIn("12-15 July", subject)
        self.assertIn("found you on World66", body)
        self.assertIn("no commission", body)
        self.assertIn("No more enquiries like this", body)
        self.assertIn(TRAVELLER["email"], body)

    def test_the_traveller_is_told_nothing_has_gone_out_yet(self):
        subject, body = outreach.build_confirmation(
            a_draft(), [load_page(PROVIDER)], TRAVELLER, "https://world66.ai/concierge/confirm/x"
        )

        self.assertIn("Confirm", subject)
        self.assertIn("Nothing has reached them yet", body)
        self.assertIn("Cardy Adventures", body)


@override_settings(CONCIERGE_PREVIEW_KEY="open-sesame")
class EnquiryEndpointTest(SimpleTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patcher = mock.patch.dict(
            "os.environ", {"CONCIERGE_LEDGER": str(Path(self.tmp.name) / "enq.jsonl")}
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def post(self, **payload):
        return self.client.post(
            "/concierge/enquiry", json.dumps(payload), content_type="application/json"
        )

    def test_it_is_shut_to_anyone_without_the_preview_cookie(self):
        self.assertEqual(self.post(token="x", name="Sam", email="sam@example.com").status_code, 404)

    def test_an_unverified_address_gets_a_confirmation_and_no_operator_is_written_to(self):
        unlocked(self)
        sent = []
        with mock.patch.object(mail, "is_configured", return_value=True), \
             mock.patch.object(mail, "send", side_effect=lambda *a, **k: sent.append(a) or "id1"):
            response = self.post(
                token=outreach.sign_draft(a_draft()), name="Sam", email="sam@example.com"
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0][0], "sam@example.com")

    def test_a_bad_address_is_refused(self):
        unlocked(self)
        with mock.patch.object(mail, "is_configured", return_value=True), \
             mock.patch.object(mail, "send") as send:
            response = self.post(
                token=outreach.sign_draft(a_draft()), name="Sam", email="not-an-address"
            )

        self.assertEqual(response.status_code, 400)
        send.assert_not_called()

    def test_a_filled_honeypot_is_answered_politely_and_sends_nothing(self):
        unlocked(self)
        with mock.patch.object(mail, "is_configured", return_value=True), \
             mock.patch.object(mail, "send") as send:
            response = self.post(
                token=outreach.sign_draft(a_draft()), name="Sam",
                email="sam@example.com", website="http://spam.example",
            )

        self.assertEqual(response.status_code, 200)
        send.assert_not_called()

    def test_a_forged_draft_is_refused(self):
        unlocked(self)
        with mock.patch.object(mail, "is_configured", return_value=True), \
             mock.patch.object(mail, "send") as send:
            response = self.post(token="not-a-token", name="Sam", email="sam@example.com")

        self.assertEqual(response.status_code, 400)
        send.assert_not_called()


class ConfirmAndSendTest(SimpleTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ledger = Path(self.tmp.name) / "enq.jsonl"
        patcher = mock.patch.dict("os.environ", {"CONCIERGE_LEDGER": str(self.ledger)})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.token = outreach.sign_confirmation(
            {"draft": a_draft(), "traveller": TRAVELLER}
        )

    def test_opening_the_link_sends_nothing(self):
        # Mail clients and spam filters fetch links on their own; a GET that
        # sent the enquiry would put it out without anybody deciding to.
        with mock.patch.object(mail, "is_configured", return_value=True), \
             mock.patch.object(mail, "send") as send:
            response = self.client.get(f"/concierge/confirm/{self.token}")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Send this enquiry?")
        send.assert_not_called()

    def test_the_button_sends_it_with_the_traveller_on_the_reply_to(self):
        calls = []
        with mock.patch.object(mail, "is_configured", return_value=True), \
             mock.patch.object(mail, "send",
                               side_effect=lambda *a, **k: calls.append((a, k)) or "id1"):
            response = self.client.post(f"/concierge/confirm/{self.token}")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Cardy Adventures")
        (to, subject, body), kwargs = calls[0]
        self.assertEqual(to, load_page(PROVIDER).meta["email"])
        self.assertEqual(kwargs["reply_to"], TRAVELLER["email"])
        self.assertIn("no-enquiries", body)

    def test_the_link_works_once(self):
        with mock.patch.object(mail, "is_configured", return_value=True), \
             mock.patch.object(mail, "send", return_value="id1") as send:
            self.client.post(f"/concierge/confirm/{self.token}")
            self.assertEqual(send.call_count, 1)
            response = self.client.post(f"/concierge/confirm/{self.token}")

        self.assertEqual(send.call_count, 1)
        self.assertContains(response, "Already sent")

    def test_a_failed_recipient_can_be_retried_without_resending_successes(self):
        token = outreach.sign_confirmation({
            "draft": a_draft((PROVIDER, OTHER_PROVIDER)),
            "traveller": TRAVELLER,
        })
        with mock.patch.object(mail, "is_configured", return_value=True), \
             mock.patch.object(mail, "send", side_effect=["id1", "", "id2"]) as send:
            first = self.client.post(f"/concierge/confirm/{token}")
            second = self.client.post(f"/concierge/confirm/{token}")

        self.assertContains(first, "Did not go through")
        self.assertContains(second, "Sent")
        self.assertEqual(send.call_count, 3)
        recipients = [call.args[0] for call in send.call_args_list]
        self.assertEqual(recipients.count(load_page(PROVIDER).meta["email"]), 1)

    def test_every_send_lands_in_the_ledger(self):
        with mock.patch.object(mail, "is_configured", return_value=True), \
             mock.patch.object(mail, "send", return_value="id1"):
            self.client.post(f"/concierge/confirm/{self.token}")

        rows = [json.loads(line) for line in self.ledger.read_text().splitlines()]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["provider_path"], PROVIDER)
        self.assertEqual(rows[0]["message_id"], "id1")

    def test_an_expired_link_sends_nothing(self):
        with mock.patch.object(mail, "is_configured", return_value=True), \
             mock.patch.object(mail, "send") as send:
            response = self.client.post("/concierge/confirm/rubbish")

        self.assertEqual(response.status_code, 400)
        send.assert_not_called()

    def test_an_operator_who_opted_out_after_signing_is_still_dropped(self):
        # The signed token names paths, not addresses, so the check happens
        # against the page as it is at send time.
        page = load_page(PROVIDER)
        page.meta["no_enquiries"] = True
        with mock.patch.object(mail, "is_configured", return_value=True), \
             mock.patch.object(mail, "send") as send, \
             mock.patch("concierge.outreach.load_page", return_value=page):
            response = self.client.post(f"/concierge/confirm/{self.token}")

        self.assertEqual(response.status_code, 400)
        send.assert_not_called()


def _signed(body, secret_bytes=b"0123456789abcdef", stamp=None):
    import base64, hashlib, hmac, time as _time
    stamp = str(stamp or int(_time.time()))
    sig = base64.b64encode(hmac.new(secret_bytes, f"msg_1.{stamp}.".encode() + body,
                                    hashlib.sha256).digest()).decode()
    secret = "whsec_" + base64.b64encode(secret_bytes).decode()
    return secret, {"svix-id": "msg_1", "svix-timestamp": stamp, "svix-signature": f"v1,{sig}"}


class WebhookSignatureTest(SimpleTestCase):
    def test_a_correct_signature_passes(self):
        body = b'{"type": "email.received"}'
        secret, headers = _signed(body)
        self.assertTrue(inbound.signature_ok(headers, body, secret))

    def test_a_changed_body_or_old_timestamp_fails(self):
        body = b'{"type": "email.received"}'
        secret, headers = _signed(body)
        self.assertFalse(inbound.signature_ok(headers, body + b" ", secret))
        secret, headers = _signed(body, stamp=1_000_000)
        self.assertFalse(inbound.signature_ok(headers, body, secret))

    def test_the_endpoint_is_shut_without_a_secret_and_refuses_bad_signatures(self):
        self.assertEqual(self.client.post("/concierge/mail", "{}",
                                          content_type="application/json").status_code, 404)
        with override_settings(RESEND_WEBHOOK_SECRET="whsec_" + "a" * 24):
            response = self.client.post("/concierge/mail", "{}", content_type="application/json")
        self.assertEqual(response.status_code, 401)

    def test_a_signed_event_is_handed_on(self):
        body = json.dumps({"type": "email.received", "data": {"email_id": "abc-1"}}).encode()
        secret, headers = _signed(body)
        extra = {f"HTTP_{k.upper().replace('-', '_')}": v for k, v in headers.items()}
        with override_settings(RESEND_WEBHOOK_SECRET=secret), \
             mock.patch.object(inbound, "handle_later") as later:
            response = self.client.post("/concierge/mail", body,
                                        content_type="application/json", **extra)
        self.assertEqual(response.status_code, 200)
        later.assert_called_once_with("abc-1")


def received(**overrides):
    message = {
        "from": "Jane Traveller <jane@example.com>",
        "to": ["concierge@world66.ai"],
        "received_for": [],
        "subject": "Ometepe in March",
        "message_id": "<m2@example.com>",
        "text": "Two of us, four days on Ometepe in March. Volcano or kayak?",
        "authentication": {"spf": "pass", "dkim": "pass", "dmarc": "pass"},
        "headers": {"references": ["<m1@example.com>"]},
    }
    message.update(overrides)
    return message


class MailRefusalTest(SimpleTestCase):
    def test_an_ordinary_verified_mail_is_answered(self):
        self.assertEqual(inbound.refusal(received()), "")

    def test_mail_we_cannot_verify_is_not_answered(self):
        message = received(authentication={"spf": "pass", "dkim": "fail", "dmarc": "fail"})
        self.assertEqual(inbound.refusal(message), "sender not verified")

    def test_machinery_and_lists_are_not_answered(self):
        self.assertEqual(inbound.refusal(received(headers={"auto-submitted": "auto-replied"})),
                         "automated")
        self.assertEqual(inbound.refusal(received(headers={"list-id": "<x.example.com>"})),
                         "mailing list")
        self.assertEqual(inbound.refusal(received(headers={"precedence": "bulk"})),
                         "mailing list")

    def test_another_agent_is_answered_but_not_forever(self):
        agentish = {"auto-submitted": "auto-replied", "agent": "Trip bot; operator=example.com"}
        self.assertEqual(inbound.refusal(received(headers=agentish)), "")
        long = dict(agentish, references=[f"<{n}@x>" for n in range(12)])
        self.assertEqual(inbound.refusal(received(headers=long)), "thread too long")

    def test_mail_for_someone_else_or_from_ourselves_is_not_answered(self):
        self.assertEqual(inbound.refusal(received(to=["richard@world66.ai"])),
                         "not addressed to the concierge")
        self.assertEqual(inbound.refusal(received(**{"from": "Richard <richard@world66.ai>"})),
                         "from ourselves")


class MailReplyTest(SimpleTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        override = override_settings(CONCIERGE_DATA_DIR=self.tmp.name)
        override.enable()
        self.addCleanup(override.disable)

    def run_handle(self, message, reply=("Kayak the Istián. World66 concierge", {"usage": {}})):
        with mock.patch.object(inbound, "fetch", return_value=message), \
             mock.patch.object(agent, "reply", return_value=reply) as agent_reply, \
             mock.patch.object(mail, "send", return_value="sent-1") as send:
            outcome = inbound.handle("abc-1")
        return outcome, agent_reply, send

    def test_the_reply_goes_in_the_same_thread_and_says_it_is_an_agent(self):
        outcome, agent_reply, send = self.run_handle(received())

        self.assertEqual(outcome, "")
        self.assertEqual(agent_reply.call_args.kwargs["channel"], "mail")
        to, subject, body = send.call_args.args
        headers = send.call_args.kwargs["headers"]
        self.assertEqual((to, subject), ("jane@example.com", "Re: Ometepe in March"))
        self.assertEqual(headers["In-Reply-To"], "<m2@example.com>")
        self.assertEqual(headers["References"], "<m1@example.com> <m2@example.com>")
        self.assertEqual(headers["Auto-Submitted"], "auto-replied")
        self.assertIn("operator=world66.ai", headers["Agent"])
        self.assertIn("Kayak the Istián", body)
        self.assertEqual(usage.summary()["totals"]["turns"], 1)

    def test_a_mangled_references_field_still_yields_the_ids(self):
        message = received(headers={"references": [
            '<["<a@gmail.com>","<b@ses.com>"]> <c@gmail.com> <d@ses.com>']})
        self.assertEqual(inbound._references(message),
                         ["<a@gmail.com>", "<b@ses.com>", "<c@gmail.com>", "<d@ses.com>"])

    def test_references_given_as_json_text_go_out_as_plain_ids(self):
        message = received(headers={"references": '["<a@gmail.com>","<b@ses.com>"]'})
        _, _, send = self.run_handle(message)

        self.assertEqual(send.call_args.kwargs["headers"]["References"],
                         "<a@gmail.com> <b@ses.com> <m2@example.com>")

    def test_the_thread_is_read_back_when_the_reply_does_not_quote_it(self):
        first = {"message_id": "<a@gmail.com>", "id": "r1"}
        ours = {"message_id": "<b@ses.com>", "id": "s1", "from": "World66 concierge <concierge@world66.ai>"}
        details = {
            inbound.API + "r1": {"text": "Seven days in Suriname, jungle please", "subject": "Suriname"},
            "https://api.resend.com/emails/s1": {
                "text": "Try Cardy Adventures.\n\nThe enquiry, to Cardy:\nblah\n\n--\nI'm an AI"},
        }

        class Response:
            def __init__(self, body):
                self.body = body
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False
            def read(self):
                return json.dumps(self.body).encode()

        def fake_open(request, timeout):
            url = request.full_url.split("?")[0]
            if url == inbound.API.rstrip("/"):
                return Response({"data": [first]})
            if url == "https://api.resend.com/emails":
                return Response({"data": [ours]})
            return Response(details[url])

        reply = received(text="schrijf de aanvraag maar\n\n-- \nSent with Meelboek",
                         subject="Re: Suriname",
                         headers={"references": ["<a@gmail.com> <b@ses.com>"]})
        with mock.patch("urllib.request.urlopen", side_effect=fake_open), \
             mock.patch.object(mail, "api_key", return_value="key"):
            turns = inbound.history(reply)

        self.assertEqual([t["role"] for t in turns], ["user", "assistant", "user"])
        self.assertIn("Suriname", turns[0]["content"])
        self.assertEqual(turns[1]["content"], "Try Cardy Adventures.")
        self.assertEqual(turns[2]["content"], "schrijf de aanvraag maar")

    def test_an_empty_answer_is_not_mailed(self):
        outcome, _, send = self.run_handle(received(), reply=("  ", {"usage": {}}))

        self.assertEqual(outcome, "empty reply")
        send.assert_not_called()

    def test_the_agent_reads_the_subject_too(self):
        _, agent_reply, _ = self.run_handle(received(subject="7 dagen in Suriname",
                                                     text="Kun je 2 leuke tours voorstellen"))

        question = agent_reply.call_args.args[0][0]["content"]
        self.assertIn("7 dagen in Suriname", question)
        self.assertIn("Kun je 2 leuke tours voorstellen", question)

    OPERATOR = "southamerica/suriname/paramaribo/cardy_adventures"

    def draft_reply(self):
        token = outreach.sign_draft({"subject": "Jungle, 7 days", "message": "Two of us.",
                                     "providers": [self.OPERATOR]})
        draft = {"token": token, "providers": [{"title": "Cardy Adventures",
                                                "path": self.OPERATOR}]}
        return self.run_handle(received(), reply=("Here it is.", {"draft": draft}))

    def test_a_drafted_enquiry_is_shown_and_offered_for_approval(self):
        _, _, send = self.draft_reply()

        body = send.call_args.args[2]
        offer = send.call_args.kwargs["headers"]["Agent-Action-Offer"]
        self.assertIn("The enquiry, to Cardy Adventures", body)
        self.assertIn("Two of us.", body)
        self.assertIn('reply with "send"', body)
        self.assertNotIn("/concierge/confirm/", body)
        self.assertRegex(offer, r'^id=[0-9a-f]{16}; label="Send the enquiry to Cardy Adventures"; reply=send$')

    def approve(self, **overrides):
        ledger = Path(self.tmp.name) / "enq.jsonl"
        reply = received(**{"message_id": "<m3@example.com>", "subject": "Re: Ometepe in March",
                            "headers": {"references": ["<m1@example.com>", "<m2@example.com>",
                                                       "<ours@world66.ai>"]},
                            **overrides})
        with mock.patch.dict("os.environ", {"CONCIERGE_LEDGER": str(ledger)}):
            return self.run_handle(reply)

    def test_replying_send_sends_it_without_asking_the_model(self):
        self.draft_reply()

        outcome, agent_reply, send = self.approve(text="Send!\n\nOn Fri, Jane wrote:\n> stuff")

        self.assertEqual(outcome, "")
        agent_reply.assert_not_called()
        to_operator, to_traveller = send.call_args_list
        self.assertEqual(to_operator.kwargs["reply_to"], "jane@example.com")
        self.assertIn('on-behalf-of="jane@example.com"', to_operator.kwargs["headers"]["Agent"])
        self.assertEqual(to_traveller.args[0], "jane@example.com")
        self.assertIn("Sent to Cardy Adventures", to_traveller.args[2])

    def test_the_websites_confirmation_mail_can_be_approved_by_reply(self):
        token = outreach.sign_confirmation({
            "draft": {"subject": "Jungle", "message": "Two of us.", "providers": [self.OPERATOR]},
            "traveller": {"name": "Jane", "email": "jane@example.com"},
        })
        inbound.offer(outreach.confirmation_id(token), token, "jane@example.com", "Send it")

        outcome, _, send = self.approve(text="verstuur",
                                        headers={"references": ["<confirmation@resend>"]})

        self.assertEqual(outcome, "")
        self.assertIn("Sent to Cardy Adventures", send.call_args_list[-1].args[2])

    def test_a_test_setup_can_send_enquiries_to_itself(self):
        self.draft_reply()
        with mock.patch.dict("os.environ", {"CONCIERGE_ENQUIRY_REDIRECT": "me@example.com"}):
            _, _, send = self.approve(text="verstuur")

        self.assertEqual(send.call_args_list[0].args[0], "me@example.com")

    def test_the_meelboek_button_approves_through_its_header(self):
        _, _, send = self.draft_reply()
        ident = re.search(r"id=(\w+)", send.call_args.kwargs["headers"]["Agent-Action-Offer"]).group(1)

        outcome, _, send = self.approve(text="send", headers={"agent-action": ident})

        self.assertEqual(outcome, "")
        self.assertIn("Sent to Cardy Adventures", send.call_args_list[-1].args[2])

    def test_a_send_quoted_further_down_is_not_an_approval(self):
        self.draft_reply()

        outcome, agent_reply, _ = self.approve(
            text="Can you make it three people?\n\n> send")

        self.assertEqual(outcome, "")
        agent_reply.assert_called_once()

    def test_only_the_person_it_was_offered_to_can_approve(self):
        self.draft_reply()

        outcome, _, send = self.approve(**{"from": "Mallory <mallory@example.com>",
                                           "text": "send"})

        self.assertEqual(outcome, "approval without an open offer")
        self.assertEqual(send.call_count, 1)  # only the 'no longer open' note
        self.assertIn("no longer open", send.call_args.args[2])

    def test_a_refused_mail_costs_nothing_and_is_counted(self):
        outcome, agent_reply, send = self.run_handle(
            received(authentication={"dmarc": "fail"}))

        self.assertEqual(outcome, "sender not verified")
        agent_reply.assert_not_called()
        send.assert_not_called()

    def test_a_webhook_delivered_twice_is_answered_once(self):
        with mock.patch.object(inbound, "handle") as handle, \
             mock.patch("threading.Thread") as thread:
            inbound.handle_later("abc-2")
            inbound.handle_later("abc-2")
        self.assertEqual(thread.call_count, 1)


class AgentHeaderTest(SimpleTestCase):
    def test_every_mail_says_it_comes_from_an_agent(self):
        sent = {}

        class Response:
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False
            def read(self):
                return b'{"id": "x"}'

        def fake_open(request, timeout):
            sent.update(json.loads(request.data))
            return Response()

        with mock.patch("urllib.request.urlopen", side_effect=fake_open):
            mail.send("op@example.com", "Hi", "Text")
        self.assertEqual(sent["headers"]["Auto-Submitted"], "auto-generated")
        self.assertTrue(sent["headers"]["Agent"].startswith("World66 concierge;"))

        headers = mail.agent_headers(on_behalf_of="jane@example.com")
        self.assertIn('on-behalf-of="jane@example.com"', headers["Agent"])


class LanguageTest(SimpleTestCase):
    CARDY = "southamerica/suriname/paramaribo/cardy_adventures"

    def test_an_enquiry_to_a_dutch_speaking_operator_needs_the_dutch_text_too(self):
        card, note = agent._build_draft({"providers": [self.CARDY], "subject": "Jungle",
                                         "message": "Two of us, seven days."})
        self.assertIsNone(card)
        self.assertIn("Dutch", note)

        card, _ = agent._build_draft({"providers": [self.CARDY], "subject": "Jungle",
                                      "message": "Two of us, seven days.",
                                      "message_local": "Met z'n tweeën, zeven dagen."})
        draft = outreach.load_draft(card["token"])
        self.assertEqual((draft["language"], draft["message_local"]),
                         ("nl", "Met z'n tweeën, zeven dagen."))

    def test_the_operator_reads_english_and_then_their_own_language(self):
        provider = load_page(self.CARDY)
        draft = {"subject": "Jungle", "message": "Two of us, seven days.",
                 "language": "nl", "message_local": "Met z'n tweeën, zeven dagen."}
        _, body = outreach.build_enquiry(provider, draft, {"name": "Jane", "email": "j@x.com"},
                                         "https://world66.ai/x", "https://world66.ai/o")

        english, dutch = body.split("--- Hetzelfde bericht in het Nederlands ---")
        self.assertIn("found you on World66", english)
        self.assertIn("Two of us, seven days.", english)
        self.assertIn("vond u op World66", dutch)
        self.assertIn("Met z'n tweeën, zeven dagen.", dutch)

    def test_the_lines_around_the_agents_reply_follow_its_language(self):
        lang, text = inbound.split_language("lang: nl\nHier is je aanvraag.")
        self.assertEqual((lang, text), ("nl", "Hier is je aanvraag."))

        token = outreach.sign_draft({"subject": "Jungle", "message": "Two of us.",
                                     "providers": [self.CARDY], "language": "nl",
                                     "message_local": "Met z'n tweeën."})
        draft = {"token": token, "providers": [{"title": "Cardy Adventures", "path": self.CARDY}]}
        with override_settings(CONCIERGE_DATA_DIR=tempfile.mkdtemp()):
            _, body, headers = inbound.compose(received(), "lang: nl\nHier is hij.", {"draft": draft})

        self.assertTrue(body.startswith("Hier is hij."))
        self.assertIn("De aanvraag, aan Cardy Adventures:", body)
        self.assertIn("Two of us.", body)
        self.assertIn("Met z'n tweeën.", body)
        self.assertIn('antwoord met "verstuur"', body)
        self.assertIn("AI-assistent van World66", body)
        self.assertIn("Agent-Action-Offer", headers)
