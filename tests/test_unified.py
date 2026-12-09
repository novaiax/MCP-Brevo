import os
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
               "DEFAULT_SENDER_EMAIL": "owner@example.test",
               "BREVO_TRACKED_RECIPIENTS": "test@example.test"}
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
        call.assert_not_awaited()

    async def test_same_thread_fail_closed(self):
        with self.assertRaisesRegex(ValueError, "même fil"):
            await self.draft(same_thread_required=True)

    async def test_send_requires_approval_and_tracking(self):
        d = await self.draft(reference_suivi="owned-test-route")
        with patch.object(u, "request", new_callable=AsyncMock) as call:
            with self.assertRaisesRegex(ValueError, "Accord"):
                await tool("send_prepared")(d["preparation_id"], False)
            with self.assertRaisesRegex(ValueError, "Suivi"):
                await tool("send_prepared")(d["preparation_id"], True)
        call.assert_not_awaited()

    async def test_no_contact_permission_no_send(self):
        os.environ["BREVO_OPEN_TRACKING_VERIFIED"] = "true"
        d = await self.draft()
        with patch.object(u, "request", new_callable=AsyncMock) as call:
            with self.assertRaisesRegex(ValueError, "autorisation destinataire"):
                await tool("send_prepared")(d["preparation_id"], True)
        call.assert_not_awaited()

    async def test_server_allowlist_and_html_escape(self):
        os.environ["BREVO_OPEN_TRACKING_VERIFIED"] = "true"
        draft = await tool("preview_tracked_email")("other@example.test", "Test", "<p>text</p>",
                                                  reference_suivi="someone-said-yes")
        self.assertIn("&lt;p&gt;", draft["draft"]["htmlContent"])
        with patch.object(u, "request", new_callable=AsyncMock) as call:
            with self.assertRaisesRegex(ValueError, "autorisation destinataire"):
                await tool("send_prepared")(draft["preparation_id"], True)
        call.assert_not_awaited()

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
        os.environ["BREVO_OPEN_TRACKING_VERIFIED"] = "true"
        d = await self.draft(reference_suivi="owned-test-route")
        sender = {"senders": [{"email": "owner@example.test", "active": True}]}
        with patch.object(u, "request", new=AsyncMock(side_effect=[sender, {"messageId": "<test>"}, sender])) as call:
            result = await tool("send_prepared")(d["preparation_id"], True)
            self.assertTrue(result["accepted_by_brevo"])
            self.assertIsNone(result["delivered"])
            self.assertEqual(call.await_args_list[1].args, ("POST", "/smtp/email"))
            self.assertEqual(call.await_args_list[1].kwargs["payload"]["to"], [{"email": "test@example.test"}])
            with self.assertRaisesRegex(ValueError, "déjà tentée"):
                await tool("send_prepared")(d["preparation_id"], True)
        self.assertEqual(call.await_count, 3)

    async def test_inactive_sender_and_scoped_events(self):
        os.environ["BREVO_OPEN_TRACKING_VERIFIED"] = "true"
        d = await self.draft(reference_suivi="owned-test-route")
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
                reply = await c.post("/mcp", headers={**headers, "Authorization":
                    "Bearer " + os.environ["MCP_BREVO_BEARER_TOKEN"]},
                    json={"jsonrpc":"2.0","id":2,"method":"tools/call",
                          "params":{"name":"brevo_capabilities","arguments":{}}})
                self.assertEqual(reply.status_code, 200, reply.text)
                self.assertFalse(reply.json()["result"].get("isError", False))
