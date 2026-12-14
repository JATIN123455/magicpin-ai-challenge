import copy
import json
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

import bot


ROOT = Path(__file__).resolve().parents[1]
CATEGORY = json.loads((ROOT / "dataset/categories/dentists.json").read_text())
MERCHANT = json.loads((ROOT / "dataset/merchants_seed.json").read_text())["merchants"][0]
TRIGGER = json.loads((ROOT / "dataset/triggers_seed.json").read_text())["triggers"][0]
NOW = "2026-04-26T10:35:00Z"


class MerchantBotTests(unittest.TestCase):
    def setUp(self) -> None:
        with bot.lock:
            for contexts in bot.store.values():
                contexts.clear()
            bot.conversations.clear()
            bot.sent.clear()
            bot.opted_out.clear()
        self.client = TestClient(bot.app)

    def push(self, scope: str, context_id: str, payload: dict, version: int = 1):
        return self.client.post(
            "/v1/context",
            json={
                "scope": scope,
                "context_id": context_id,
                "version": version,
                "payload": payload,
                "delivered_at": "2026-04-26T10:00:00Z",
            },
        )

    def seed_research_contexts(self) -> None:
        self.assertEqual(self.push("category", "dentists", CATEGORY).status_code, 200)
        self.assertEqual(
            self.push("merchant", MERCHANT["merchant_id"], MERCHANT).status_code,
            200,
        )
        self.assertEqual(
            self.push("trigger", TRIGGER["id"], TRIGGER).status_code,
            200,
        )

    def test_health_and_metadata_contracts(self) -> None:
        health = self.client.get("/v1/healthz")
        self.assertEqual(health.status_code, 200)
        self.assertEqual(health.json()["status"], "ok")
        self.assertEqual(
            health.json()["contexts_loaded"],
            {"category": 0, "merchant": 0, "customer": 0, "trigger": 0},
        )

        metadata = self.client.get("/v1/metadata")
        self.assertEqual(metadata.status_code, 200)
        self.assertEqual(metadata.json()["model"], "deterministic-rules")
        self.assertTrue(
            {"team_name", "team_members", "contact_email", "version", "submitted_at"}
            <= metadata.json().keys()
        )

    def test_context_versions_accept_only_newer_valid_payloads(self) -> None:
        accepted = self.push("category", "dentists", CATEGORY)
        self.assertEqual(accepted.status_code, 200)
        self.assertEqual(accepted.json()["ack_id"], "ack_dentists_v1")

        stale = self.push("category", "dentists", CATEGORY, 1)
        self.assertEqual(stale.status_code, 409)
        self.assertEqual(stale.json()["reason"], "stale_version")
        self.assertEqual(stale.json()["current_version"], 1)

        updated_category = copy.deepcopy(CATEGORY)
        updated_category["display_name"] = "Updated dentists"
        self.assertEqual(self.push("category", "dentists", updated_category, 2).status_code, 200)
        self.assertEqual(bot.get_context("category", "dentists")["display_name"], "Updated dentists")
        older = self.push("category", "dentists", CATEGORY, 1)
        self.assertEqual(older.status_code, 409)
        self.assertEqual(older.json()["current_version"], 2)

        invalid = self.client.post(
            "/v1/context",
            json={"scope": [], "context_id": "bad", "version": True, "payload": []},
        )
        self.assertEqual(invalid.status_code, 400)
        self.assertEqual(invalid.json(), {"accepted": False, "reason": "invalid_context"})

    def test_tick_personalizes_with_latest_context_and_suppresses_duplicates(self) -> None:
        self.seed_research_contexts()
        updated_merchant = copy.deepcopy(MERCHANT)
        updated_merchant["identity"]["owner_first_name"] = "Asha"
        self.assertEqual(
            self.push("merchant", MERCHANT["merchant_id"], updated_merchant, 2).status_code,
            200,
        )

        request = {
            "now": NOW,
            "available_triggers": [TRIGGER["id"], TRIGGER["id"]],
        }
        response = self.client.post("/v1/tick", json=request)
        self.assertEqual(response.status_code, 200)
        actions = response.json()["actions"]
        self.assertEqual(len(actions), 1)
        action = actions[0]
        self.assertIn("Dr. Asha", action["body"])
        self.assertIn("124 high-risk adults", action["body"])
        self.assertIn("JIDA Oct 2026, p.14", action["body"])
        self.assertEqual(action["trigger_id"], TRIGGER["id"])
        self.assertEqual(action["customer_id"], None)
        self.assertEqual(action["cta"], "open_ended")

        # A different trigger carrying the same suppression key must not re-message this merchant.
        duplicate_trigger = copy.deepcopy(TRIGGER)
        duplicate_trigger["id"] = "trg_duplicate"
        self.assertEqual(
            self.push("trigger", "trg_duplicate", duplicate_trigger).status_code,
            200,
        )
        second = self.client.post(
            "/v1/tick",
            json={"now": NOW, "available_triggers": ["trg_duplicate"]},
        )
        self.assertEqual(second.json(), {"actions": []})
        self.assertEqual(self.client.post("/v1/tick", json=request).json(), {"actions": []})

    def test_tick_skips_missing_expired_and_mismatched_contexts(self) -> None:
        self.seed_research_contexts()
        missing = self.client.post(
            "/v1/tick",
            json={"now": NOW, "available_triggers": ["not_loaded"]},
        )
        self.assertEqual(missing.status_code, 200)
        self.assertEqual(missing.json(), {"actions": []})

        expired = copy.deepcopy(TRIGGER)
        expired["id"] = "trg_expired"
        expired["expires_at"] = "2026-04-26T10:00:00Z"
        self.assertEqual(self.push("trigger", "trg_expired", expired).status_code, 200)
        mismatch = copy.deepcopy(TRIGGER)
        mismatch["id"] = "trg_mismatch"
        mismatch["payload"]["category"] = "salons"
        self.assertEqual(self.push("trigger", "trg_mismatch", mismatch).status_code, 200)

        response = self.client.post(
            "/v1/tick",
            json={
                "now": NOW,
                "available_triggers": ["trg_expired", "trg_mismatch"],
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"actions": []})

        invalid_now = self.client.post(
            "/v1/tick",
            json={"now": "not-a-time", "available_triggers": []},
        )
        self.assertEqual(invalid_now.status_code, 400)
        self.assertEqual(invalid_now.json(), {"reason": "invalid_now"})

    def test_reply_handles_intent_idempotency_and_opt_out(self) -> None:
        self.seed_research_contexts()
        tick = self.client.post(
            "/v1/tick",
            json={"now": NOW, "available_triggers": [TRIGGER["id"]]},
        )
        action = tick.json()["actions"][0]
        reply_request = {
            "conversation_id": action["conversation_id"],
            "merchant_id": MERCHANT["merchant_id"],
            "customer_id": None,
            "from_role": "merchant",
            "message": "Yes, please send the takeaway",
            "received_at": NOW,
            "turn_number": 2,
        }
        sent = self.client.post("/v1/reply", json=reply_request)
        self.assertEqual(sent.status_code, 200)
        self.assertEqual(sent.json()["action"], "send")
        self.assertIn("Practical takeaway:", sent.json()["body"])
        self.assertEqual(self.client.post("/v1/reply", json=reply_request).json(), sent.json())

        reply_request.update(message="STOP", turn_number=3)
        stopped = self.client.post("/v1/reply", json=reply_request)
        self.assertEqual(stopped.json()["action"], "end")
        self.assertEqual(stopped.json()["rationale"], "Opt-out respected")

        new_trigger = copy.deepcopy(TRIGGER)
        new_trigger["id"] = "trg_after_opt_out"
        new_trigger["suppression_key"] = "research:after-opt-out"
        self.assertEqual(self.push("trigger", new_trigger["id"], new_trigger).status_code, 200)
        after_opt_out = self.client.post(
            "/v1/tick",
            json={"now": NOW, "available_triggers": [new_trigger["id"]]},
        )
        self.assertEqual(after_opt_out.json(), {"actions": []})

        invalid = self.client.post(
            "/v1/reply",
            json={"conversation_id": action["conversation_id"], "message": 5},
        )
        self.assertEqual(invalid.status_code, 400)


if __name__ == "__main__":
    unittest.main()
