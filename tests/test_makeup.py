"""Make-up batches: close-time judgement, private boards and session service."""
from itertools import product

from tests.test_cycle import EvidenceCase


def privacy_holds(size, rosters, counts, truth):
    """Independent check that no neighbour's status can be inferred."""
    constrained = [row for row in product((0, 1), repeat=size)
                   if all(sum(row[index] for index in roster) == count
                          for roster, count in zip(rosters, counts))]
    for viewer in range(size):
        known = [row for row in constrained if row[viewer] == truth[viewer]]
        if not known:
            return False
        for neighbour in range(size):
            if neighbour == viewer:
                continue
            if not any(row[neighbour] == 0 for row in known):
                return False
            if not any(row[neighbour] == 1 for row in known):
                return False
    return True


def reference_optimum(truth, rosters):
    """Exhaustively maximize (households, sessions) over privately publishable sets."""
    size = len(truth)
    best = (0, 0)
    for choice in product((0, 1), repeat=len(rosters)):
        members = [number for number, used in enumerate(choice) if used]
        published = [rosters[number] for number in members]
        counts = [sum(truth[index] for index in roster) for roster in published]
        if not privacy_holds(size, published, counts, truth):
            continue
        reached = {index for number in members for index in rosters[number] if truth[index]}
        best = max(best, (len(reached), len(members)))
    return best


class MakeupCase(EvidenceCase):
    def name(self, number):
        return f"reader-{number:02d}"

    def seek(self, number):
        return f"file-{number:02d}"

    def audience(self, number):
        return {"shelf": "reading-room", "actor": self.name(number), "expected_epoch": 0,
                "role": "visitor", "channels": ["residents"], "scopes": ["published"],
                "sponsor": "none", "expires": 80}

    def prepare(self, count=12):
        self.seed()
        for number in range(1, count + 1):
            self.call("register-audience", self.audience(number))
            self.call("open-alley-notice-question",
                      self.sample["request"] | {"actor": self.name(number), "file": self.seek(number)})
        self.call("open-makeup-batch", {"batch": "autumn-batch", "shelf": "reading-room"})
        for number in range(1, count + 1):
            self.call("register-makeup-household", {"batch": "autumn-batch",
                                                   "actor": self.name(number),
                                                   "file": self.seek(number), "turn": 1})

    def fresh(self, pending, rosters):
        """Rebuild the whole fixture on a new database for one scenario."""
        if self.db.exists():
            self.db.unlink()
        self.reopen()
        self.prepare()
        for number in pending:
            self.revoke(number)
        self.close()
        for number, roster in enumerate(rosters, 1):
            self.group(f"block-{number}", roster)

    def renew(self, number):
        return self.call("register-audience", self.audience(number) | {"expected_epoch": 1, "expires": 90})

    def revoke(self, number):
        with self.app.storage.connection() as conn:
            epoch = conn.execute("SELECT max(epoch) FROM reader_profiles WHERE shelf=? AND actor=?",
                                 ("reading-room", self.name(number))).fetchone()[0]
        return self.call("revoke-audience", {"shelf": "reading-room", "actor": self.name(number),
                                            "expected_epoch": epoch})

    def group(self, name, members):
        return self.call("register-makeup-group", {"batch": "autumn-batch", "group": name,
                                                  "roster": [self.name(number) for number in members]})

    def close(self):
        return self.call("close-makeup-batch", {"batch": "autumn-batch"})

    def board(self):
        return self.call("read-makeup-board", {"batch": "autumn-batch"})

    def publish(self):
        return self.call("publish-makeup-board", {"batch": "autumn-batch"})


class JudgementTests(MakeupCase):
    def test_renewal_changes_proof_without_adding_pending_households(self):
        self.prepare()
        before = {number: self.call("read-current-evidence",
                                    {"file": self.seek(number), "actor": self.name(number),
                                     "turn": 1})["proof"] for number in range(1, 13)}
        for number in range(1, 13):
            self.assertEqual(self.renew(number)["epoch"], 2)
        review = self.call("recheck-proof-set", {
            "shelf": "reading-room", "actor": self.name(1), "channel": "residents",
            "questions": [{"query": self.sample["request"]["query"], "proof": before[1]}]})
        self.assertTrue(review["report"][0]["changed"])
        self.assertTrue(review["report"][0]["issuable"])
        for number in range(1, 13):
            current = self.call("read-current-evidence",
                                {"file": self.seek(number), "actor": self.name(number), "turn": 1})
            self.assertNotEqual(current["proof"], before[number])
            self.assertTrue(current["decision"]["issuable"])

    def test_renewal_alone_never_adds_pending_households(self):
        self.prepare()
        for number in range(1, 13):
            self.renew(number)
        closed = self.close()
        self.assertEqual((closed["households"], closed["pending_count"]), (12, 0))

    def test_close_marks_households_without_issuable_answer(self):
        self.prepare()
        for number in range(1, 5):
            self.revoke(number)
        closed = self.close()
        self.assertEqual(closed["pending_count"], 4)
        private = self.call("inspect-makeup-batch", {"batch": "autumn-batch"})
        self.assertEqual(private["pending"], [self.name(number) for number in range(1, 5)])
        self.assertEqual(private["members"][0]["close_state"], "profile_unavailable")
        self.assertEqual(private["members"][-1]["pending"], False)

    def test_registration_requires_an_issuable_original_question(self):
        self.prepare(count=2)
        self.revoke(1)
        self.call("open-makeup-batch", {"batch": "second-batch", "shelf": "reading-room"})
        self.expect_error("register-makeup-household",
                          {"batch": "second-batch", "actor": self.name(1),
                           "file": self.seek(1), "turn": 1}, 403, "profile_unavailable")

    def test_question_turn_must_belong_to_the_household(self):
        self.prepare(count=2)
        self.call("open-makeup-batch", {"batch": "second-batch", "shelf": "reading-room"})
        self.expect_error("register-makeup-household",
                          {"batch": "second-batch", "actor": self.name(1),
                           "file": self.seek(2), "turn": 1}, 404, "question_file_unknown")

    def test_closed_batch_refuses_late_registration(self):
        self.prepare(count=1)
        self.close()
        self.expect_error("register-makeup-household",
                          {"batch": "autumn-batch", "actor": self.name(1),
                           "file": self.seek(1), "turn": 1}, 409, "batch_closed")


class BoardTests(MakeupCase):
    def test_board_publishes_group_names_and_exact_pending_counts(self):
        self.fresh([1, 2, 7, 8], [list(range(1, 7)), list(range(7, 13))])
        posted = self.publish()
        self.assertTrue(posted["published"])
        latest = self.board()["boards"][-1]["sessions"]
        self.assertEqual({entry["group"]: entry["pending_count"] for entry in latest},
                         {"block-1": 2, "block-2": 2})
        self.assertEqual(self.board()["board"], posted["board"])

    def test_published_counts_pass_independent_privacy_check(self):
        self.fresh([1, 2, 7, 8], [list(range(1, 7)), list(range(7, 13))])
        self.publish()
        latest = self.board()["boards"][-1]["sessions"]
        rosters = [[number - 1 for number in range(1, 7)], [number - 1 for number in range(7, 13)]]
        counts = [entry["pending_count"] for entry in latest]
        truth = [int(number in {1, 2, 7, 8}) for number in range(1, 13)]
        self.assertTrue(privacy_holds(12, rosters, counts, truth))

    def test_identifying_a_neighbour_blocks_publication(self):
        self.fresh([1], [list(range(1, 13))])
        posted = self.publish()
        self.assertFalse(posted["published"])
        self.assertEqual(self.board()["boards"], [])

    def test_small_roster_without_masking_neighbours_is_blocked(self):
        self.fresh([1, 2], [[1, 2, 3], [4, 5, 6]])
        self.assertFalse(self.publish()["published"])

    def test_late_application_is_appended_to_the_next_board(self):
        self.fresh([1, 2, 7, 8], [list(range(1, 7)), list(range(7, 13))])
        first = self.publish()
        self.group("block-3", [1, 2, 9, 10])
        second = self.publish()
        self.assertTrue(second["published"])
        self.assertEqual(second["board"], first["board"] + 1)
        self.assertEqual(second["opened"], ["block-3"])
        self.assertEqual(second["sessions"], 3)
        self.assertEqual(second["households"], 4)
        history = self.board()["boards"]
        self.assertEqual([entry["board"] for entry in history], [1, 2])
        self.assertEqual(history[0], {"board": 1, "sessions": [
            {"group": "block-1", "pending_count": 2},
            {"group": "block-2", "pending_count": 2}]})

    def test_no_eligible_group_opens_nothing(self):
        self.fresh([1, 2, 7, 8], [list(range(1, 7))])
        self.publish()
        self.assertEqual(self.publish(), {"batch": "autumn-batch", "board": 1, "opened": [],
                                          "published": False, "changed": False,
                                          "sessions": 1, "households": 2})
        self.assertEqual(self.board()["board"], 1)


class GuardTests(MakeupCase):
    def test_board_and_choice_require_a_closed_batch(self):
        self.prepare(count=2)
        self.group("block-1", [1, 2])
        for action in ("publish-makeup-board", "choose-makeup-sessions"):
            with self.subTest(action=action):
                self.expect_error(action, {"batch": "autumn-batch"}, 409, "batch_open")

    def test_empty_batch_cannot_close_or_publish(self):
        self.prepare(count=1)
        self.call("open-makeup-batch", {"batch": "empty-batch", "shelf": "reading-room"})
        self.expect_error("close-makeup-batch", {"batch": "empty-batch"}, 409, "batch_empty")
        self.expect_error("read-makeup-board", {"batch": "missing"}, 404, "batch_unknown")

    def test_group_roster_is_fixed_and_must_use_registered_households(self):
        self.prepare(count=3)
        self.close()
        self.group("block-1", [1, 2])
        self.expect_error("register-makeup-group",
                          {"batch": "autumn-batch", "group": "block-1", "roster": ["reader-02"]},
                          409, "group_conflict")
        self.expect_error("register-makeup-group",
                          {"batch": "autumn-batch", "group": "block-2", "roster": ["reader-09"]},
                          422, "invalid_action_input")
        self.assertEqual(self.group("block-1", [1, 2])["changed"], False)

    def test_batch_holds_at_most_twelve_households(self):
        self.prepare()
        self.call("register-audience", self.audience(13))
        self.call("open-alley-notice-question",
                  self.sample["request"] | {"actor": self.name(13), "file": self.seek(13)})
        self.expect_error("register-makeup-household",
                          {"batch": "autumn-batch", "actor": self.name(13),
                           "file": self.seek(13), "turn": 1}, 409, "batch_full")

    def test_batch_admits_at_most_eight_groups(self):
        self.prepare()
        self.close()
        for number in range(1, 9):
            self.group(f"block-{number}", [number])
        self.expect_error("register-makeup-group",
                          {"batch": "autumn-batch", "group": "block-9", "roster": ["reader-09"]},
                          409, "group_limit")


class ChoiceTests(MakeupCase):
    CASES = [
        ([1, 2, 7, 8], [[1, 2, 3, 4, 5, 6], [7, 8, 9, 10, 11, 12]]),
        ([1, 2, 3, 7, 8], [[1, 2, 3, 4, 5, 6], [1, 2, 7, 8, 9, 10], [5, 6, 9, 10, 11, 12]]),
        ([1, 2, 4, 5, 7], [[1, 2, 3, 4], [1, 2, 4, 5, 6], [3, 5, 7, 8], [1, 6, 7, 8, 9, 10]]),
        ([2, 3, 6, 7, 10], [[2, 3, 4, 5], [2, 3, 6, 7], [1, 6, 7, 8], [9, 10, 11, 12]]),
    ]

    def test_reported_optima_match_brute_force(self):
        for pending, rosters in self.CASES:
            with self.subTest(pending=pending):
                self.fresh(pending, rosters)
                private = self.call("choose-makeup-sessions", {"batch": "autumn-batch"})
                truth = [int(number in pending) for number in range(1, 13)]
                indices = [[number - 1 for number in roster] for roster in rosters]
                self.assertEqual(reference_optimum(truth, indices),
                                 (private["most_households"]["households"],
                                  private["most_households"]["sessions"]))
                self.assertGreaterEqual(private["most_sessions"]["sessions"],
                                        private["most_households"]["sessions"])
                self.assertGreaterEqual(private["most_households"]["households"],
                                        private["most_sessions"]["households"])

    def test_published_board_follows_the_chosen_plan(self):
        self.fresh([1, 2, 7, 8], [[1, 2, 3, 4, 5, 6], [7, 8, 9, 10, 11, 12]])
        private = self.call("choose-makeup-sessions", {"batch": "autumn-batch"})
        posted = self.publish()
        self.assertEqual(sorted(posted["opened"]), sorted(private["most_households"]["groups"]))
        self.assertEqual((posted["sessions"], posted["households"]),
                         (private["most_households"]["sessions"],
                          private["most_households"]["households"]))


class ServiceTests(MakeupCase):
    def servable(self, pending=None, rosters=None):
        self.fresh(pending or [1, 2, 7, 8],
                   rosters or [list(range(1, 7)), list(range(7, 13))])
        return self.publish()

    def serve(self, number, group="block-1"):
        return self.call("serve-makeup-household", {"batch": "autumn-batch",
                                                    "actor": self.name(number), "group": group})

    def restore(self, number):
        with self.app.storage.connection() as conn:
            epoch = conn.execute("SELECT max(epoch) FROM reader_profiles WHERE shelf=? AND actor=?",
                                 ("reading-room", self.name(number))).fetchone()[0]
        return self.call("register-audience", {"shelf": "reading-room", "actor": self.name(number),
                                               "expected_epoch": epoch, "role": "visitor",
                                               "channels": ["residents"], "scopes": ["published"],
                                               "sponsor": "none", "expires": 90})

    def turns(self, number):
        with self.app.storage.connection() as conn:
            return conn.execute("SELECT turn FROM saved_questions WHERE file=? ORDER BY turn",
                                (self.seek(number),)).fetchall()

    def test_pending_household_keeps_opportunity_until_answer_is_issuable(self):
        self.servable()
        self.expect_error("serve-makeup-household",
                          {"batch": "autumn-batch", "actor": self.name(1), "group": "block-1"},
                          403, "profile_unavailable")
        self.assertEqual([row[0] for row in self.turns(1)], [1])
        self.assertIsNone(self.call("read-makeup-household",
                                    {"batch": "autumn-batch", "actor": self.name(1)})["session"])
        self.restore(1)
        served = self.serve(1)
        self.assertEqual((served["state"], served["turn"]), ("attended", 2))
        self.assertEqual(served["decision"]["issuable"], True)

    def test_new_turn_answers_the_registered_question_not_a_follow_up(self):
        self.prepare()
        self.call("refine-evidence-question", {"file": self.seek(1), "actor": self.name(1),
                                               "expected_turn": 1, "change": {"lamp": "L99"}})
        for number in (1, 2, 7, 8):
            self.revoke(number)
        self.close()
        self.group("block-1", list(range(1, 7)))
        self.group("block-2", list(range(7, 13)))
        self.assertTrue(self.publish()["published"])
        self.restore(1)
        served = self.serve(1)
        answer = self.call("read-current-evidence",
                           {"file": self.seek(1), "actor": self.name(1), "turn": served["turn"]})
        self.assertEqual(answer["query"]["lamp"], "L42")
        self.assertTrue(answer["decision"]["issuable"])
        self.assertEqual(answer["decision"]["state"], "resident_notice_ready")

    def test_repeated_and_concurrent_service_adds_one_turn(self):
        from concurrent.futures import ThreadPoolExecutor
        self.servable()
        for number in (1, 2, 7, 8):
            self.restore(number)
        group = {1: "block-1", 2: "block-1", 7: "block-2", 8: "block-2"}

        def attempt(number):
            try:
                return self.call("serve-makeup-household", {"batch": "autumn-batch",
                                                            "actor": self.name(number),
                                                            "group": group[number]})
            except Exception as exc:  # concurrent duplicate may surface as a conflict
                return exc

        with ThreadPoolExecutor(4) as pool:
            list(pool.map(attempt, (1, 1, 2, 2)))
        for number in (1, 2):
            self.assertEqual([row[0] for row in self.turns(number)], [1, 2])
            view = self.call("read-makeup-household", {"batch": "autumn-batch",
                                                       "actor": self.name(number)})
            self.assertEqual((view["session"]["board"], view["session"]["turn"]), (1, 2))
        again = self.serve(1)
        self.assertEqual((again["changed"], again["turn"]), (False, 2))
        self.assertEqual([row[0] for row in self.turns(1)], [1, 2])

    def test_board_counts_do_not_change_after_service(self):
        self.servable()
        before = self.board()["boards"]
        self.restore(1)
        self.serve(1)
        self.assertEqual(self.board()["boards"], before)
        self.assertEqual(self.call("inspect-makeup-batch",
                                   {"batch": "autumn-batch"})["pending_count"], 4)

    def test_only_pending_and_rostered_households_may_attend(self):
        self.servable()
        self.expect_error("serve-makeup-household",
                          {"batch": "autumn-batch", "actor": self.name(3), "group": "block-1"},
                          409, "not_pending")
        self.expect_error("serve-makeup-household",
                          {"batch": "autumn-batch", "actor": self.name(1), "group": "block-2"},
                          403, "not_on_roster")
        self.expect_error("serve-makeup-household",
                          {"batch": "autumn-batch", "actor": self.name(1), "group": "missing"},
                          404, "group_unknown")

    def test_household_reads_own_registration_only(self):
        self.servable()
        view = self.call("read-makeup-household", {"batch": "autumn-batch", "actor": self.name(1)})
        self.assertEqual(view["file"], self.seek(1))
        self.assertTrue(view["pending"])
        self.assertEqual(view["close_state"], "profile_unavailable")
        self.expect_error("read-makeup-household",
                          {"batch": "autumn-batch", "actor": "reader-99"}, 404, "household_unknown")


class PerformanceTests(MakeupCase):
    def test_board_publication_p95_stays_under_budget(self):
        import time
        self.fresh(list(range(1, 13)), [
            [1, 2, 3, 4, 5, 6], [1, 2, 3, 7, 8, 9], [4, 5, 6, 10, 11, 12],
            [1, 2, 7, 8], [3, 4, 9, 10], [5, 6, 11, 12],
            [1, 3, 5, 7, 9, 11], [2, 4, 6, 8, 10, 12]])
        durations = []
        for _ in range(20):
            start = time.perf_counter()
            self.call("choose-makeup-sessions", {"batch": "autumn-batch"})
            durations.append(time.perf_counter() - start)
        durations.sort()
        self.assertLess(durations[int(len(durations) * 0.95) - 1], 0.250)
