"""Exercise bridge persistence with the real State, Notion adapter and AI provider."""

from io import BytesIO
import json
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
from urllib.error import HTTPError
from uuid import UUID

from deutsch_studio import bridge, state
from deutsch_studio.engine import Sprint
from deutsch_studio.notion import CARDS_SOURCE, Notion
from deutsch_studio.provider import Provider
from deutsch_studio.state import State

from test_notion import CARD, ORIGINAL, OTHER, MockNotion, evidence, response_list, rich
from test_provider import GRADE, REQUEST, Reply, Transport, envelope


PROFILE = "isolated-test-profile"
OLD_AI = "https://old-ai.example/v1"
NEW_AI = "https://new-ai.example/v1"
WATERMARK = "2026-12-12T20:00:00.000Z"
EDITED = "2026-12-13T09:00:00.000Z"


class BridgeTests(TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.db = State(directory)
        self.now = 1797200000
        self.enterContext(patch.object(state, "time", SimpleNamespace(time=lambda: self.now)))
        self.remote = MockNotion()
        self.vault = self.enterContext(patch.object(bridge.vault, "read", side_effect=AssertionError(
            "Unexpected real credential request",
        )))

    def client(self):
        return Notion("mock-notion-token", opener=self.remote)

    def queued(self, event_id):
        with self.db.transaction(write=False) as conn:
            row = conn.execute("SELECT * FROM outbox WHERE id=?", (event_id,)).fetchone()
            self.assertIsNotNone(row)
            return dict(row)

    def restart(self):
        self.db = State(self.db.folder)

    def provider_transport(self, transport):
        self.vault.side_effect = lambda account: {
            bridge.vault.account(PROFILE, OLD_AI): "mock-old-ai-token",
            bridge.vault.account(PROFILE, NEW_AI): "mock-new-ai-token",
        }[account]
        self.enterContext(patch.object(bridge, "Provider", side_effect=lambda folder, settings, key: Provider(
            folder, settings, key, opener=transport, clock=lambda: self.now, sleep=lambda _: None,
        )))

    def enable_ai(self, *, endpoint=OLD_AI, confirmed=True):
        self.db.set("settings", {"ai": {
            "enabled": True, "free_confirmed": confirmed, "provider": "compatible",
            "base_url": endpoint, "model": "local-test-model", "cache_enabled": False, "retries": 0,
        }})

    def test_lost_create_response_reopens_and_recovers_without_duplicate(self):
        event = evidence(id="ambiguous-create")
        self.db.enqueue("notion", event)

        def fail_after_create(method, parts, body, result):
            if method == "POST" and parts == ["pages"]:
                self.assertEqual(self.queued(event["id"])["receipt"], 1)
                raise TimeoutError("Response was lost after remote commit")

        self.remote.hook = fail_after_create
        self.assertEqual(bridge.deliver(self.db, self.client()), 0)
        self.assertEqual(self.remote.created, 1)
        self.restart()
        pending = self.queued(event["id"])
        self.assertEqual((pending["status"], pending["receipt"], pending["tries"], pending["error"]),
                         ("ready", 1, 1, "transport_error"))
        self.assertEqual(pending["due"], self.now + 30)
        self.remote.hook = None
        self.assertEqual(bridge.deliver(self.db, self.client()), 0)
        self.now += 30
        self.assertEqual(bridge.deliver(self.db, self.client()), 1)
        self.assertEqual(self.db.metrics()["notion/sent"], 1)
        self.assertEqual(self.remote.created, 1)
        self.assertEqual(len(self.remote.writes()), 2)  # Creation and relation only.
        self.assertEqual(len(self.client().cards()[0]["evidence"]), 1)
        self.assertEqual(bridge.deliver(self.db, self.client()), 0)

    def test_rate_limit_releases_explicitly_rejected_receipt_then_retries(self):
        event = evidence(id="rejected-create")
        self.db.enqueue("notion", event)
        original = self.remote.respond

        def reject_create(method, parts, body, query):
            if method == "POST" and parts == ["pages"]:
                self.assertEqual(self.queued(event["id"])["receipt"], 1)
                raise HTTPError("https://api.notion.com/v1/pages", 429, "throttled",
                                {"Retry-After": "45"}, BytesIO())
            return original(method, parts, body, query)

        with patch.object(self.remote, "respond", side_effect=reject_create):
            self.assertEqual(bridge.deliver(self.db, self.client()), 0)
        self.restart()
        rejected = self.queued(event["id"])
        self.assertEqual((rejected["status"], rejected["receipt"], rejected["tries"]),
                         ("ready", 0, 1))
        self.assertEqual(rejected["due"], self.now + 45)
        self.assertEqual(self.remote.created, 0)
        self.now += 44
        self.assertEqual(bridge.deliver(self.db, self.client()), 0)
        self.now += 1
        self.assertEqual(bridge.deliver(self.db, self.client()), 1)
        self.assertEqual(self.remote.created, 1)
        self.assertEqual(self.queued(event["id"])["status"], "sent")

    def test_preconnection_failure_is_retryable_without_receipt_deadlock(self):
        import socket
        from urllib.error import URLError
        event=evidence(id="unresolved-host")
        self.db.enqueue("notion",event)
        client=self.client()
        original=self.remote.respond
        def offline(method,parts,body,query):
            if method=="POST" and parts==["pages"]:
                raise URLError(socket.gaierror(8,"DNS unavailable"))
            return original(method,parts,body,query)
        with patch.object(self.remote,"respond",side_effect=offline):
            self.assertEqual(bridge.deliver(self.db,client),0)
        self.assertEqual(self.queued(event["id"])["receipt"],0)
        self.assertEqual(self.remote.created,0)
        self.now+=31
        self.assertEqual(bridge.deliver(self.db,client),1)
        self.assertEqual(self.remote.created,1)

    def test_disable_after_archive_stops_relation_patch_and_resumes(self):
        active=[True]
        event=evidence(id="paused-after-insert")
        self.db.enqueue("notion",event)
        def accepted(method,parts,body,result):
            if method=="POST" and parts==["pages"]:active[0]=False
        self.remote.hook=accepted
        self.assertEqual(bridge.deliver(self.db,self.client(),lambda:active[0]),0)
        self.assertEqual(self.queued(event["id"])["receipt"],1)
        self.assertEqual(len(self.remote.writes()),1)
        self.remote.hook=None
        self.now+=31
        self.assertEqual(bridge.deliver(self.db,self.client()),1)
        self.assertEqual(len(self.remote.writes()),2)
        self.assertEqual(self.remote.created,1)

    def test_invisible_receipt_stays_pending_and_read_only_across_restart(self):
        event = evidence(id="receipt-still-pending")
        self.db.enqueue("notion", event)
        self.db.receipt(event["id"])
        self.restart()
        self.assertEqual(bridge.deliver(self.db, self.client()), 0)
        current = self.queued(event["id"])
        self.assertEqual((current["status"], current["receipt"], current["error"]),
                         ("ready", 1, "receipt_pending"))
        self.assertEqual(self.remote.writes(), [])

    def test_unverified_event_goes_to_review_without_blocking_valid_evidence(self):
        self.db.enqueue("notion", evidence(id="unverified", verified=False))
        self.now += 1
        self.db.enqueue("notion", evidence(id="verified"))
        self.assertEqual(bridge.deliver(self.db, self.client()), 1)
        invalid = self.queued("unverified")
        self.assertEqual((invalid["status"], invalid["receipt"], invalid["error"]),
                         ("review", 0, "unverified_event"))
        self.assertEqual(self.queued("verified")["status"], "sent")
        self.assertEqual(self.remote.created, 1)

    def test_fetch_manual_preview_does_not_grant_push_and_disabled_skips_transport(self):
        event = evidence(id="no-push-permission")
        self.db.enqueue("notion", event)
        self.assertIsNone(bridge.fetch(self.db, PROFILE, client=self.client()))
        self.assertEqual(self.remote.requests, [])
        result = bridge.fetch(self.db, PROFILE, manual=True, client=self.client())
        self.assertEqual(len(result["rows"]), 1)
        self.assertIn("回传 0 条", result["status"])
        self.assertEqual(self.remote.writes(), [])
        self.assertEqual(self.queued(event["id"])["status"], "ready")
        self.db.set("settings", {"disabled": True, "push": True, "sync": True})
        request_count = len(self.remote.requests)
        self.assertIsNone(bridge.fetch(self.db, PROFILE, manual=True, client=self.client()))
        self.assertEqual(len(self.remote.requests), request_count)
        self.vault.assert_not_called()

    def test_revoking_push_mid_batch_leaves_later_event_ready(self):
        self.db.set("settings", {"push": True})
        self.db.enqueue("notion", evidence(id="push-first"))
        self.now += 1
        self.db.enqueue("notion", evidence(id="push-second"))

        def revoke_after_first_create(method, parts, body, result):
            if method == "POST" and parts == ["pages"]:
                self.db.set("settings", {"push": False})

        self.remote.hook = revoke_after_first_create
        result = bridge.fetch(self.db, PROFILE, client=self.client())
        self.assertIn("已回传 0 条", result["status"])
        self.assertEqual(self.queued("push-first")["status"], "ready")
        self.assertEqual(self.queued("push-first")["receipt"], 1)
        self.assertEqual(self.queued("push-first")["error"], "send_paused")
        self.assertEqual(len(self.remote.writes()),1)
        self.assertEqual(self.queued("push-second")["status"], "ready")
        self.assertEqual(self.queued("push-second")["receipt"], 0)

    def test_revoking_push_during_remote_lookup_prevents_first_write(self):
        self.db.set("settings", {"push": True})
        self.db.enqueue("notion", evidence(id="paused-before-write"))

        def revoke_before_create(method, parts, body, result):
            if method == "POST" and parts[-1] == "query" and parts[1] != CARDS_SOURCE:
                self.db.set("settings", {"push": False})

        self.remote.hook = revoke_before_create
        result = bridge.fetch(self.db, PROFILE, client=self.client())
        self.assertIn("已回传 0 条", result["status"])
        self.assertEqual(self.remote.writes(), [])
        paused = self.queued("paused-before-write")
        self.assertEqual((paused["status"], paused["receipt"], paused["error"]),
                         ("ready", 0, "send_paused"))

    def test_incremental_fetch_keeps_watermark_until_preview_is_applied(self):
        self.db.set("settings", {"sync": True})
        self.db.set("watermark", WATERMARK)
        self.remote.patch_page(CARD, {
            "题目": {"title": rich("和朋友们一起")},
            "德语速览": {"rich_text": rich("朋友 → mit Freunden")},
        })
        other = self.remote.add_page(CARDS_SOURCE, OTHER, {
            "题目": "待在家里", "德语速览": "zu Hause bleiben", "模块": "语法",
        })
        other["last_edited_time"] = EDITED
        self.remote.card_query = lambda query: (
            response_list([other]) if query.get("start_cursor") == "next-page"
            else response_list([self.remote.pages[CARD]], cursor="next-page")
        )

        result = bridge.fetch(self.db, PROFILE, client=self.client())
        self.assertEqual([row["card_id"] for row in result["rows"]], [CARD, OTHER])
        self.assertEqual(result["rows"][0]["answer"], "mit Freunden")
        self.assertEqual(result["watermark"], EDITED)
        self.restart()
        self.assertEqual(self.db.get("watermark"), WATERMARK)
        self.assertEqual(self.remote.writes(), [])
        queries = [payload for method, path, payload, _, _ in self.remote.requests
                   if method == "POST" and path.endswith("/query")]
        self.assertEqual([body["filter"]["last_edited_time"] for body in queries],
                         [{"on_or_after": WATERMARK}, {"on_or_after": WATERMARK}])
        self.assertEqual(queries[1]["start_cursor"], "next-page")

    def test_incremental_page_failure_does_not_return_partial_preview(self):
        self.db.set("settings", {"sync": True})
        self.db.set("watermark", WATERMARK)

        def fail_second_page(query):
            if query.get("start_cursor") == "next-page":
                raise TimeoutError
            return response_list([self.remote.pages[CARD]], cursor="next-page")

        self.remote.card_query = fail_second_page
        result = bridge.fetch(self.db, PROFILE, client=self.client())
        self.assertIn("transport_error", result["status"])
        self.assertNotIn("rows", result)
        self.assertNotIn("watermark", result)
        self.restart()
        self.assertEqual(self.db.get("watermark"), WATERMARK)
        self.remote.card_query = None
        recovered = bridge.fetch(self.db, PROFILE, client=self.client())
        self.assertEqual([row["id"] for row in recovered["rows"]], [CARD])

    def test_fetch_stages_changed_original_from_allowlist_only(self):
        self.db.set("settings", {"sync": True})
        self.db.set("sources", [ORIGINAL])
        self.remote.pages[ORIGINAL] = {
            "object": "page", "id": str(UUID(ORIGINAL)), "last_edited_time": EDITED,
        }
        self.remote.append(ORIGINAL, [
            {"type": "to_do", "to_do": {"rich_text": rich("已掌握｜lernen — 学习")}},
        ])
        self.remote.add_page(CARDS_SOURCE, OTHER, {
            "题目": "待在家里", "德语速览": "zu Hause bleiben", "模块": "语法",
            "原知识页": f"https://app.notion.com/p/{UUID(int=234).hex}",
        })
        self.remote.card_query = lambda _: response_list([self.remote.pages[CARD], self.remote.pages[OTHER]])
        result = bridge.fetch(self.db, PROFILE, client=self.client())
        self.assertEqual(self.db.get("source_links"), {ORIGINAL: CARD})
        self.assertEqual(self.db.get("staged_times"), {ORIGINAL: EDITED})
        self.assertIsNone(self.db.get("page_times"))
        self.assertEqual([row["answer"] for row in result["rows"] if row["id"].startswith(f"{ORIGINAL}-")],
                         ["lernen"])
        self.assertEqual([path for _, path, _, _, _ in self.remote.requests if "/blocks/" in path],
                         [f"/v1/blocks/{UUID(ORIGINAL)}/children"])

    def test_deferred_ai_recovers_after_restart_without_rewriting_training(self):
        self.enable_ai()
        unit = {
            "id": "notion:test/main", "base": "notion:test", "sense": "main",
            "kind": "sentence", "deck": "Notion", "module": "语法", "open": True,
            "prompt": REQUEST["prompt"], "target": REQUEST["target"], "word": "",
            "fields": {"text": [REQUEST["reference"]]},
        }
        trainer = Sprint(self.db, bridge.config(self.db), clock=lambda: self.now)
        question = trainer.start([unit])
        answers = {"text": REQUEST["answer"]}
        request = bridge.make_request(question, answers)
        first_result = trainer.submit(question["token"], answers, ai={"status": "pending"}, pending=request)
        self.assertFalse(first_result["passed"])
        event_id = question["token"]
        result = {**GRADE, "knowledge_id": request["knowledge_id"], "fields": {"text": "correct"}}
        transport = Transport(TimeoutError(), envelope(result))
        self.provider_transport(transport)
        self.now += 60
        self.assertIsNone(bridge.fetch(self.db, PROFILE, client=self.client()))
        self.assertEqual(self.remote.requests, [])
        failed = self.queued(event_id)
        self.assertEqual((failed["status"], failed["error"], failed["tries"]),
                         ("ready", "timeout", 1))
        self.assertEqual(len(transport.requests), 1)
        self.restart()
        before = (self.db.summary(trainer.day), self.db.fields(), self.db.get("session"))
        self.now += 30
        bridge.drain_ai(self.db, PROFILE)
        remaining = self.queued(event_id)
        self.assertEqual((remaining["status"], remaining["error"]), ("feedback", ""))
        feedback = json.loads(remaining["body"])["result"]
        self.assertTrue(feedback["semantic_correct"])
        self.assertFalse(feedback["target_met"])
        self.assertEqual((self.db.summary(trainer.day), self.db.fields(), self.db.get("session")), before)
        self.assertEqual(len(transport.requests), 2)
        bridge.drain_ai(self.db, PROFILE)
        self.assertEqual(len(transport.requests), 2)
        self.assertNotIn("notion/ready", self.db.metrics())

    def test_queued_ai_for_old_endpoint_goes_to_review_before_transport(self):
        transport = Transport()
        self.provider_transport(transport)
        self.enable_ai(endpoint=NEW_AI)
        self.db.enqueue("ai", {"id": "old-ai", "endpoint": OLD_AI, "request": REQUEST})
        bridge.drain_ai(self.db, PROFILE)
        old = self.queued("old-ai")
        self.assertEqual((old["status"], old["error"]), ("review", "endpoint_changed"))
        self.assertEqual(transport.requests, [])

    def test_switching_ai_endpoint_during_drain_cannot_use_stale_worker(self):
        self.enable_ai()
        self.db.enqueue("ai", {"id": "first-ai", "endpoint": OLD_AI, "request": REQUEST})
        self.now += 1
        second = {**REQUEST, "knowledge_id": "grammar-02"}
        self.db.enqueue("ai", {"id": "second-ai", "endpoint": NEW_AI, "request": second})
        requests = []

        def transport(request, timeout):
            body = json.loads(json.loads(request.data)["messages"][-1]["content"])
            requests.append((body["knowledge_id"], request.full_url))
            if body["knowledge_id"] == REQUEST["knowledge_id"]:
                self.enable_ai(endpoint=NEW_AI)
            return Reply(envelope({**GRADE, "knowledge_id": body["knowledge_id"]}))

        self.provider_transport(transport)
        bridge.drain_ai(self.db, PROFILE)
        self.assertEqual(self.queued("first-ai")["status"], "feedback")
        self.assertNotIn((second["knowledge_id"], OLD_AI + "/chat/completions"), requests)
        if self.queued("second-ai")["status"] == "ready":
            bridge.drain_ai(self.db, PROFILE)
        self.assertEqual(self.queued("second-ai")["status"], "feedback")
        self.assertEqual(requests, [(REQUEST["knowledge_id"], OLD_AI + "/chat/completions"),
                                    (second["knowledge_id"], NEW_AI + "/chat/completions")])

    def test_revoking_free_confirmation_during_ai_drain_stops_later_requests(self):
        self.enable_ai()
        self.db.enqueue("ai", {"id": "first-ai", "endpoint": OLD_AI, "request": REQUEST})
        self.now += 1
        second = {**REQUEST, "knowledge_id": "grammar-02"}
        self.db.enqueue("ai", {"id": "second-ai", "endpoint": OLD_AI, "request": second})
        requests = []

        def transport(request, timeout):
            body = json.loads(json.loads(request.data)["messages"][-1]["content"])
            requests.append(body["knowledge_id"])
            self.enable_ai(confirmed=False)
            return Reply(envelope({**GRADE, "knowledge_id": body["knowledge_id"]}))

        self.provider_transport(transport)
        bridge.drain_ai(self.db, PROFILE)
        self.assertEqual(self.queued("first-ai")["status"], "feedback")
        self.assertEqual(self.queued("second-ai")["status"], "ready")
        self.assertEqual(requests, [REQUEST["knowledge_id"]])
