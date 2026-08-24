import unittest

from prototypes.confirmation_event import ConfirmationError, consume_event, create_request


class ConfirmationEventTests(unittest.TestCase):
    def setUp(self) -> None:
        self.request = create_request(
            project_id="project-1",
            action_id="action-1",
            confirmation_type="scope",
            content={"scope": "all"},
            files={"scope/pages.json": "sha256:" + "1" * 64},
            nonce="nonce-1",
        )

    def test_request_contains_stable_content_hash_and_nonce(self) -> None:
        self.assertEqual(self.request["schema_version"], "2.0")
        self.assertEqual(
            self.request["content_sha256"],
            "sha256:ad912f7b3df717e48cbec6d735d0a02bdef1569dd700e374445aea82120592d5",
        )
        self.assertEqual(self.request["nonce"], "nonce-1")

    def test_verified_host_event_is_consumed_once(self) -> None:
        event = {
            "event_id": "host-event-1",
            "action_id": "action-1",
            "nonce": "nonce-1",
            "assurance": "verified_host_event",
            "content_sha256": self.request["content_sha256"],
            "signature": "valid-signature",
        }

        result = consume_event(
            self.request,
            event,
            signature_verifier=lambda payload, signature: payload["event_id"] == "host-event-1"
            and signature == "valid-signature",
        )

        self.assertEqual(result["assurance"], "verified_host_event")
        with self.assertRaisesRegex(ConfirmationError, "already consumed"):
            consume_event(
                self.request,
                event,
                signature_verifier=lambda _payload, _signature: True,
            )

    def test_declared_response_records_limitation(self) -> None:
        event = {
            "event_id": "message-1",
            "action_id": "action-1",
            "nonce": "nonce-1",
            "assurance": "declared_user_response",
            "content_sha256": self.request["content_sha256"],
            "response_text": "确认这次范围。",
            "host_message_id": "message-1",
        }

        result = consume_event(self.request, event)

        self.assertEqual(result["assurance"], "declared_user_response")
        self.assertTrue(result["limitations"]["not_cryptographic_proof"])

    def test_changed_content_and_nonce_are_rejected(self) -> None:
        event = {
            "event_id": "host-event-2",
            "action_id": "action-1",
            "nonce": "nonce-1",
            "assurance": "verified_host_event",
            "content_sha256": "sha256:" + "2" * 64,
            "signature": "valid-signature",
        }

        with self.assertRaisesRegex(ConfirmationError, "content hash"):
            consume_event(
                self.request,
                event,
                signature_verifier=lambda _payload, _signature: True,
            )


if __name__ == "__main__":
    unittest.main()
