"""v9.2: queue stability - a request is never left half-taken, a lapsed hold is not retried
for ever, a request nobody can take is bounced less often, and the requester is told when
their request will not run."""
import queue
import sys
import unittest
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import jobs as J  # noqa: E402
import reviewqueue as RQ  # noqa: E402
from test_review_queue import (ARN, KEY, NOW, URL, Consumer, FakeSqs)  # noqa: E402,F401

THREAD = "spaces/AAA/threads/BBB"
USER = "users/123"


class Stability(Consumer):
    def setUp(self):
        super().setUp()
        self.posted = []
        self.rq._post = lambda hook, message, thread="", what="": (
            self.posted.append((message, thread)) or True)
        import config
        old = (config.get_webhook_url, config.get_docs_webhook_url)
        config.get_webhook_url = config.get_docs_webhook_url = lambda: "https://hook"
        self.addCleanup(lambda: (setattr(config, "get_webhook_url", old[0]),
                                 setattr(config, "get_docs_webhook_url", old[1])))

    def msg(self, payload, receipt="r1", receives=1):
        m = self.message(payload, receipt=receipt)
        m["MessageId"] = "msg-" + payload["request_id"]     # one message, whatever the receipt
        m["Attributes"] = {"ApproximateReceiveCount": str(receives)}
        return m

    def test_a_job_that_cannot_be_created_gives_the_request_back(self):
        self.manager.create = lambda spec: (_ for _ in ()).throw(OSError("disk full"))
        self.take(self.msg(self.pr_payload()))
        self.rq.pump(self.manager)
        self.rq._drain_ops()
        self.assertEqual(self.rq.held_count, 0, "not held (and renewed) for ever")
        self.assertEqual([c[0] for c in self.sqs.calls], ["visibility"])
        self.manager.max_parallel = 2
        self.rq.pump(self.manager)
        self.assertTrue(self.rq.capacity.is_set(), "this PRISM can take the next request")

    def test_a_stale_receipt_stops_the_delete_retry(self):
        def delete(url, region, receipt):
            raise RuntimeError("An error occurred (ReceiptHandleIsInvalid) when calling "
                               "the DeleteMessage operation")
        self.sqs.delete = delete
        self.take(self.msg(self.pr_payload()))
        self.rq.pump(self.manager)
        for j in self.manager.jobs.values():
            j.status = J.DONE
        self.rq.pump(self.manager)
        self.rq._drain_ops()
        self.assertEqual(self.rq._undeleted, {})
        self.assertIn("req-1", self.rq.done)

    def test_a_delete_that_keeps_failing_is_given_up(self):
        now = [NOW + 5]
        self.rq.clock = lambda: now[0]
        self.sqs.delete = lambda *a: (_ for _ in ()).throw(RuntimeError("network down"))
        self.take(self.msg(self.pr_payload()))
        self.rq.pump(self.manager)
        for j in self.manager.jobs.values():
            j.status = J.DONE
        self.rq.pump(self.manager)
        self.rq._drain_ops()
        self.assertEqual(len(self.rq._undeleted), 1)
        now[0] += RQ.DELETE_GIVE_UP + 60
        self.rq._retry_deletes()
        self.assertEqual(self.rq._undeleted, {})

    def test_the_same_message_again_reuses_the_one_request(self):
        self.take(self.msg(self.pr_payload()))
        self.rq.pump(self.manager)
        n = len(self.manager.jobs)
        self.take(self.msg(self.pr_payload(), receipt="r2"))
        self.rq.pump(self.manager)
        self.assertEqual(len(self.manager.jobs), n)
        self.assertEqual(self.rq.held_count, 1)
        for j in self.manager.jobs.values():
            j.status = J.DONE
        self.rq.pump(self.manager)
        self.rq._drain_ops()
        self.assertEqual(self.sqs.calls, [("delete", "r2")], "the newest receipt handle")

    def test_bounce_delay_grows_with_receives_up_to_a_cap(self):
        self.assertEqual(RQ.bounce_delay("not-set-up", 1), RQ.RELEASE_DELAY)
        self.assertGreater(RQ.bounce_delay("not-set-up", 3), RQ.bounce_delay("not-set-up", 1))
        self.assertEqual(RQ.bounce_delay("not-set-up", 99), RQ.RELEASE_CAP)
        self.assertEqual(RQ.bounce_delay("bad-signature", 99), RQ.RELEASE_CAP)
        self.assertLessEqual(RQ.bounce_delay("not-accepted", 99), RQ.NOT_ACCEPTED_CAP)

    def test_an_unsettable_request_is_released_with_the_growing_delay(self):
        del self.settings["clones"]["FE"]
        self.take(self.msg(self.pr_payload(chat_thread=THREAD), receives=3))
        self.assertEqual(self.sqs.calls, [("visibility", "r1", RQ.bounce_delay("not-set-up", 3))])

    def test_the_requester_is_told_when_the_dead_letter_limit_is_near(self):
        del self.settings["clones"]["FE"]
        payload = self.pr_payload(chat_thread=THREAD, requested_by_id=USER)
        self.take(self.msg(payload, receives=RQ.WARN_RECEIVES - 1))
        self.assertEqual(self.posted, [])
        self.take(self.msg(payload, receives=RQ.WARN_RECEIVES))
        self.take(self.msg(payload, receipt="r2", receives=RQ.WARN_RECEIVES + 1))
        self.assertEqual(len(self.posted), 1, "once per request")
        text, thread = self.posted[0][0]["text"], self.posted[0][1]
        self.assertEqual(thread, THREAD)
        self.assertIn(f"<{USER}>", text)

    def test_an_expired_or_invalid_request_is_answered_not_dropped_silently(self):
        self.take(self.msg(self.pr_payload(chat_thread=THREAD, expires_at=NOW + 1)))
        self.rq.clock = lambda: NOW + 100
        self.take(self.msg(self.pr_payload(chat_thread=THREAD, request_id="req-9",
                                           expires_at=NOW + 50), receipt="r9"))
        self.take(self.msg(self.doc_payload(chat_thread=THREAD, request_id="req-8",
                                            documents=[{"target": "BE", "branch": "a b",
                                                        "files": ["x.md"]}]), receipt="r8"))
        self.assertEqual(len(self.posted), 3)
        self.assertIn("expired", self.posted[1][0]["text"])
        self.assertIn("not a valid branch", self.posted[2][0]["text"])

    def test_nothing_is_posted_for_an_unverified_message(self):
        m = self.message(self.pr_payload(chat_thread=THREAD, expires_at=NOW + 1), key="x" * 40)
        self.take(m)
        self.assertEqual(self.posted, [])

    # ---- v9.5: a request that failed here goes back to the queue, never to the DLQ ----
    def finish(self, status, error=None, only=None):
        self.take(self.msg(self.pr_payload(chat_thread=THREAD, requested_by_id=USER)))
        self.rq.pump(self.manager)
        for i, j in enumerate(self.manager.jobs.values()):
            j.status = status if only is None or i == only else J.DONE
            j.error = error
        self.rq.pump(self.manager)
        self.rq._drain_ops()

    def test_a_failed_review_goes_back_to_the_queue_for_another_prism(self):
        self.finish(J.ERROR, "the review engine crashed")
        self.assertEqual(self.sqs.calls, [("visibility", "r1", RQ.REQUEUE_DELAY)],
                         "handed back, not deleted")
        self.assertNotIn("req-1", self.rq.done)
        self.assertIn("req-1", self.rq.failed)
        self.assertEqual(self.rq.held_count, 0)
        self.assertIn("back in the queue", self.posted[-1][0]["text"])   # after "picked up"
        self.assertEqual(self.posted[-1][1], THREAD)

    def test_it_is_not_run_again_on_the_machine_that_failed_it(self):
        self.finish(J.ERROR, "the review engine crashed")
        n = len(self.manager.jobs)
        self.sqs.calls.clear()
        self.take(self.msg(self.pr_payload(chat_thread=THREAD), receipt="r2", receives=2))
        self.assertEqual(len(self.manager.jobs), n, "no new job")
        self.assertEqual(self.sqs.calls, [("visibility", "r2", RQ.bounce_delay("failed-here", 2))])
        self.assertEqual(self.rq.held_count, 0)

    def test_a_failure_that_is_the_requests_own_is_settled_not_requeued(self):
        self.finish(J.ERROR, "PullRequestDoesNotExistException: pull request 214 not found")
        self.assertEqual(self.sqs.calls, [("delete", "r1")])
        self.assertIn("req-1", self.rq.done)

    def test_stopped_by_a_person_or_partly_reviewed_is_settled(self):
        self.finish(J.STOPPED)
        self.assertEqual(self.sqs.calls, [("delete", "r1")])

    def test_one_half_reviewed_is_settled(self):
        self.finish(J.ERROR, "the review engine crashed", only=1)
        self.assertEqual(self.sqs.calls, [("delete", "r1")])

    def test_a_queue_job_uses_this_machines_scrutiny_default(self):
        import config
        spec = RQ.build_specs(RQ.parse_payload(
            self.doc_payload(), now=NOW + 10), dict(self.settings, scrutiny="ba=deep"))[0]
        self.assertEqual(DR_scrutiny(spec, "ba"), "deep")
        spec = RQ.build_specs(RQ.parse_payload(
            self.doc_payload(), now=NOW + 10), dict(self.settings))[0]
        self.assertEqual(spec.scrutiny, config.get_cli().get("scrutiny") or "")


def DR_scrutiny(spec, role):
    import docreview
    return docreview.scrutiny_of(spec.scrutiny, role)


if __name__ == "__main__":
    unittest.main()
