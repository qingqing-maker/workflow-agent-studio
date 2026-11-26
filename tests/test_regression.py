import io
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import model_client
import review_workflow


def response(text):
    payload = {
        "status": "completed",
        "output": [{"type": "message", "content": [{"type": "output_text", "text": text}]}],
    }
    return io.BytesIO(json.dumps(payload).encode("utf-8"))


class ReviewWorkflowTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.db = Path(temp.name) / "review.sqlite3"

    def run_workflow(self, *args, exit_code=0):
        output = io.StringIO()
        errors = io.StringIO()
        argv = ["review_workflow.py", "--db", str(self.db), *args]
        with patch("sys.argv", argv), patch("sys.stdout", output), patch("sys.stderr", errors):
            if exit_code:
                with self.assertRaises(SystemExit) as raised:
                    review_workflow.main()
                self.assertEqual(raised.exception.code, exit_code)
            else:
                review_workflow.main()
        return output.getvalue(), errors.getvalue()

    def trace(self, run_id):
        output, _ = self.run_workflow("trace", run_id)
        return [json.loads(line) for line in output.splitlines()]

    def test_unknown_refund_cannot_be_confirmed(self):
        task = json.loads(self.run_workflow("start")[0])
        _, error = self.run_workflow("approve", "T001", "--refund-decision",
                                     "confirm_refund", exit_code=1)
        self.assertIn("needs_verification", error)
        pending = json.loads(self.run_workflow("show", "T001")[0])
        self.assertEqual(pending["status"], "waiting_for_review")
        approved = json.loads(self.run_workflow("approve", "T001", "--refund-decision",
                                                "needs_verification")[0])
        self.assertEqual(approved["status"], "approved")
        self.assertEqual(approved["draft"], task["draft"])
        self.assertIn("仍需核实", approved["approved_draft"])
        self.assertEqual([event["event"] for event in self.trace(task["run_id"])],
                         ["ticket_routed", "order_lookup", "draft_created",
                          "approval_rejected", "approval_accepted"])

    def check_draft_retry(self, second_result, expected_status, expected_last_event):
        replies = [response('{"route":"order_issue"}'), TimeoutError(), second_result]
        with patch.object(model_client, "load_model_config", return_value=("test-model", "test-key")), \
                patch.object(model_client, "urlopen", side_effect=replies) as model, \
                patch.object(review_workflow, "get_order", wraps=review_workflow.get_order) as lookup:
            task = json.loads(self.run_workflow("start", "--model")[0])
            self.assertEqual(model.call_count, 3)
            lookup.assert_called_once_with("A101")
        self.assertEqual(task["status"], expected_status)
        self.assertEqual(task["order_facts"]["order_id"], "A101")
        events = self.trace(task["run_id"])
        self.assertEqual(events[-1]["event"], expected_last_event)
        self.assertEqual(sum(event["event"] == "ticket_routed" for event in events), 1)
        calls = [e for e in events if e["details"].get("step") == "drafting"]
        self.assertEqual(calls[0]["details"]["error_type"], "timeout")
        self.assertEqual(len(calls), 2)
        return task, calls

    def test_draft_timeout_retries_without_repeating_lookup(self):
        task, calls = self.check_draft_retry(response("退款资格仍需核实。"),
                                            "waiting_for_review", "draft_created")
        self.assertEqual(calls[1]["status"], "succeeded")
        self.assertIn("仍需核实", task["draft"])

    def test_two_drafting_timeouts_defer_to_a_person(self):
        task, calls = self.check_draft_retry(TimeoutError(), "waiting_for_manual_review",
                                            "drafting_deferred")
        self.assertEqual(calls[1]["details"]["error_type"], "timeout")
        self.assertIsNone(task["draft"])
