import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
import brevo_unified as u
from server import mcp

def tool(name):
    return mcp._tool_manager.get_tool(name).fn

class Unified(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        cfg = {"MCP_BREVO_APPROVAL_SECRET": "approval-test-only-" * 3,
               "MCP_BREVO_BEARER_TOKEN": "gateway-test-only-" * 3,
               "MCP_BREVO_STATE": str(Path(self.temp.name) / "actions.db"),
               "DEFAULT_SENDER_EMAIL": "owner@example.test"}
        self.settings = patch.dict(os.environ, cfg, clear=True)
        self.settings.start()
        self.addCleanup(self.settings.stop)

    async def draft(self, **args):
        return await tool("preview_tracked_email")("test@example.test", "Test", "No live send", **args)

    async def test_preview_stays_offline(self):
        with patch.object(u, "request", new_callable=AsyncMock) as call:
            d = await self.draft()
        self.assertFalse(d["sent"])
        self.assertTrue(d["new_message"])
        self.assertEqual(d["draft"]["to"], [{"email": "test@example.test"}])
        self.assertEqual(d["draft"]["textContent"], "No live send")
        call.assert_not_awaited()

    async def test_preview_renders_links_and_signs_the_exact_payload(self):
        url = "https://example.test/?a=1&b=2"
        label = "Voir <offre> & tarifs"
        d = await self.draft(links=[{"url": url, "label": label}])
        self.assertEqual(d["draft"]["textContent"], f"No live send\n\n{label} : {url}")
        self.assertEqual(
            d["draft"]["htmlContent"],
            '<html><body>No live send<br><br><a href="https://example.test/?a=1&amp;b=2">'
            "Voir &lt;offre&gt; &amp; tarifs</a></body></html>",
        )
        self.assertEqual(u.verify(d["preparation_id"])["body"], d["draft"])

    async def test_preview_rejects_invalid_links(self):
        for url in ("http://example.test", "//example.test", "https:///path", "https://user@example.test",
                    "https://user:pass@example.test", "https://example.test\n", "https://example.test/a b",
                    "https://example.test\\path", "https://example.test:invalid"):
            with self.subTest(url=url), self.assertRaisesRegex(ValueError, "lien HTTPS invalide"):
                await self.draft(links=[{"url": url, "label": "Lien"}])
        for label in ("", "Deux\nlignes", "x" * 161):
            with self.subTest(label=label), self.assertRaisesRegex(ValueError, "Libellé"):
                await self.draft(links=[{"url": "https://example.test", "label": label}])
        with self.assertRaisesRegex(ValueError, "Cinq liens"):
            await self.draft(links=[{"url": "https://example.test", "label": "Lien"}] * 6)

    async def test_preview_rejects_drafts_too_large_to_verify(self):
        url = "https://example.test/?q=" + "&" * 2000
        with self.assertRaisesRegex(ValueError, "Brouillon trop volumineux"):
            await tool("preview_tracked_email")("test@example.test", "Test", "🔗" * 12000,
                                               links=[{"url": url, "label": "Lien"}] * 5)

    async def test_same_thread_fail_closed(self):
        with self.assertRaisesRegex(ValueError, "même fil"):
            await self.draft(same_thread_required=True)

    async def test_send_requires_approval(self):
        d = await self.draft()
        with patch.object(u, "request", new_callable=AsyncMock) as call:
            with self.assertRaisesRegex(ValueError, "Accord"):
                await tool("send_prepared")(d["preparation_id"], False)
        call.assert_not_awaited()

    async def test_approved_send_without_tracking_configuration_or_reference(self):
        d = await self.draft()
        sender = {"senders": [{"email": "owner@example.test", "active": True}]}
        with patch.object(u, "request", new=AsyncMock(side_effect=[sender, {"messageId": "<test>"}])) as call:
            result = await tool("send_prepared")(d["preparation_id"], True)
        self.assertTrue(result["accepted_by_brevo"])
        self.assertIsNone(result["opening_recorded"])
        self.assertEqual(call.await_args.args, ("POST", "/smtp/email"))
        self.assertEqual(call.await_args.kwargs["payload"]["to"], [{"email": "test@example.test"}])

    async def test_preview_escapes_text(self):
        draft = await tool("preview_tracked_email")("other@example.test", "Test", "<p>text</p>")
        self.assertIn("&lt;p&gt;", draft["draft"]["htmlContent"])

    async def test_pixel_consent_honors_explicit_choice(self):
        explicit = await self.draft(pixel_tracking_consent=True)
        self.assertIs(explicit["draft"]["to"][0]["contactPixelTrackingConsent"], True)
        os.environ["BREVO_PIXEL_TRACKING_CONSENT_CONFIRMED"] = "true"
        declined = await self.draft(pixel_tracking_consent=False)
        self.assertIs(declined["draft"]["to"][0]["contactPixelTrackingConsent"], False)
        self.assertEqual(u.verify(declined["preparation_id"])["body"], declined["draft"])

    async def test_capabilities_and_preview_distinguish_sending_from_open_detection(self):
        for configured in (False, True):
            with self.subTest(configured=configured), patch.dict(
                os.environ, BREVO_PIXEL_TRACKING_CONSENT_CONFIRMED=str(configured).lower()
            ):
                for response in (await tool("brevo_capabilities")(), await self.draft()):
                    self.assertIs(response["tracked_sending_enabled"], True)
                    self.assertIs(response["recipient_restriction"], False)
                    self.assertIs(response["pixel_tracking_consent_confirmed"], configured)
                    self.assertIs(response["opening_detection_guaranteed"], False)
                    self.assertNotIn("tracking_verified", response)
                    self.assertNotIn("recipient_tracking_configured", response)

    async def test_signature_and_expiry(self):
        d = await self.draft()
        body, sig = d["preparation_id"].split(".")
        forged = ("A" if body[0] != "A" else "B") + body[1:] + "." + sig
        with self.assertRaises(ValueError):
            u.verify(forged)
        with patch.object(u.time, "time", return_value=0):
            old = u.issue({"kind": "test"})
        with self.assertRaisesRegex(ValueError, "expiré"):
            u.verify(old)

    async def test_mock_acceptance_then_dedup(self):
        os.environ["BREVO_PIXEL_TRACKING_CONSENT_CONFIRMED"] = "true"
        d = await self.draft(links=[{"url": "https://example.test", "label": "Lien"}])
        sender = {"senders": [{"email": "owner@example.test", "active": True}]}
        connections = []
        real_connect = sqlite3.connect

        def record_connection(path):
            connection = real_connect(path)
            connections.append(connection)
            return connection

        with (patch.object(u.sqlite3, "connect", side_effect=record_connection),
              patch.object(u, "request", new=AsyncMock(side_effect=[sender, {"messageId": "<test>"}, sender])) as call):
            result = await tool("send_prepared")(d["preparation_id"], True)
            self.assertTrue(result["accepted_by_brevo"])
            self.assertIsNone(result["delivered"])
            self.assertEqual(call.await_args_list[1].args, ("POST", "/smtp/email"))
            sent = call.await_args_list[1].kwargs["payload"]
            self.assertEqual(sent["to"], [{"email": "test@example.test", "contactPixelTrackingConsent": True}])
            self.assertEqual({key: value for key, value in sent.items() if key != "headers"}, d["draft"])
            with self.assertRaisesRegex(ValueError, "déjà tentée"):
                await tool("send_prepared")(d["preparation_id"], True)
        self.assertEqual(call.await_count, 3)
        self.assertEqual(len(connections), 2)
        for connection in connections:
            with self.assertRaisesRegex(sqlite3.ProgrammingError, "closed database"):
                connection.execute("SELECT 1")

    async def test_inactive_sender_and_scoped_events(self):
        d = await self.draft()
        sample = {"events": [{"messageId": "<wanted>", "event": "delivered"},
                             {"messageId": "<other>", "event": "opened"}]}
        with patch.object(u, "request", new=AsyncMock(side_effect=[{"senders": []}, sample])) as call:
            with self.assertRaisesRegex(ValueError, "Expéditeur"):
                await tool("send_prepared")(d["preparation_id"], True)
            result = await tool("email_event_report")("wanted")
        self.assertEqual([x["event"] for x in result["events"]], ["delivered"])
        self.assertEqual(call.await_args.kwargs["params"]["messageId"], "wanted")

    async def test_extended_writes_need_activation_and_reads_allowlisted(self):
        d = await tool("preview_brevo_write")("email.template.delete", 432)
        with patch.object(u, "request", new_callable=AsyncMock) as call:
            with self.assertRaisesRegex(ValueError, "activées"):
                await tool("send_prepared")(d["preparation_id"], True)
            with self.assertRaisesRegex(ValueError, "non exposée"):
                await tool("brevo_read")("https://example.test")
        call.assert_not_awaited()

    async def test_legacy_write_disabled(self):
        result = await tool("send_email")("test@example.test", "Test", "Subject", text_content="Test")
        self.assertIn("désactivée", result["error"])

    async def test_http_mcp_discovery_and_auth(self):
        app = mcp.streamable_http_app()
        secured = u.auth_app(app)
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=secured), base_url="http://testserver") as c:
                body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
                headers = {"Accept":"application/json, text/event-stream"}
                forbidden = await c.post("/mcp", headers=headers, json=body)
                self.assertEqual(forbidden.status_code, 401)
                allowed = await c.post("/mcp", headers={**headers, "Authorization":
                    "Bearer " + os.environ["MCP_BREVO_BEARER_TOKEN"]}, json=body)
                self.assertEqual(allowed.status_code, 200, allowed.text)
                names = {t["name"] for t in allowed.json()["result"]["tools"]}
                self.assertTrue({"send_email", "send_prepared", "preview_tracked_email",
                                 "email_event_report", "brevo_capabilities"} <= names)
                os.environ["BREVO_PIXEL_TRACKING_CONSENT_CONFIRMED"] = "true"
                reply = await c.post("/mcp", headers={**headers, "Authorization":
                    "Bearer " + os.environ["MCP_BREVO_BEARER_TOKEN"]},
                    json={"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {
                        "name": "preview_tracked_email",
                        "arguments": {"to": "test@example.test", "subject": "Test", "text": "No live send"},
                    }})
                self.assertEqual(reply.status_code, 200, reply.text)
                result = reply.json()["result"]
                self.assertFalse(result.get("isError", False), result)
                recipient = json.loads(result["content"][0]["text"])["draft"]["to"][0]
                self.assertIs(recipient["contactPixelTrackingConsent"], True)
                invalid_consent = await c.post("/mcp", headers={**headers, "Authorization":
                    "Bearer " + os.environ["MCP_BREVO_BEARER_TOKEN"]}, json={
                        "jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {
                            "name": "preview_tracked_email", "arguments": {
                                "to": "test@example.test", "subject": "Test", "text": "No live send",
                                "pixel_tracking_consent": "true",
                            },
                        },
                    })
                self.assertEqual(invalid_consent.status_code, 200, invalid_consent.text)
                self.assertTrue(invalid_consent.json()["result"]["isError"])
