from dataclasses import replace
from datetime import date, timedelta
from unittest import TestCase
from support import State, Session, Report, manual, resume, answer, on_close


def history(n=10, kinds=5, named=20, clear=20, short=7):
    """Two reports per session. The last ten have exactly named/clear hits."""
    sessions = []
    for i in range(n):
        reports = []
        for j in (0, 1):
            slot = (i - n + 10) * 2 + j
            reports.append(Report(f"{i}-{j}", (str(i % kinds),),
                                  0 <= slot < named, 0 <= slot < clear,
                                  0 <= slot // 2 < short and j == 0))
        sessions.append(Session(str(i), date(2025, 1, 1) + timedelta(days=i), tuple(reports)))
    return sessions


def check(items, s=State()):
    return on_close(s, items, complete=True)


class SupportTests(TestCase):
    def test_exact_first_threshold(self):
        s = check(history(named=16, clear=16, short=0))
        self.assertTrue(s.pending)
        self.assertEqual(s.level, "初級")

    def test_below_first(self):
        for kw in [dict(n=9), dict(kinds=4), dict(named=15), dict(clear=15)]:
            with self.subTest(kw=kw):
                self.assertFalse(check(history(**kw)).pending)

    def test_exact_second_and_window(self):
        s = check(history(30, 10, 19, 19, 7), State("標準"))
        self.assertTrue(s.pending)
        self.assertEqual(answer(s, "移行").level, "簡潔")

    def test_below_second(self):
        for args in [(29, 10), (30, 9), (30, 10, 18), (30, 10, 19, 18),
                     (30, 10, 19, 19, 6)]:
            with self.subTest(args=args):
                self.assertFalse(check(history(*args), State("標準")).pending)

    def test_short_is_per_session(self):
        h = history(30, 10, short=6)
        h = [replace(s, reports=tuple(replace(r, short=s.reports[0].short)
                                      for r in s.reports)) for s in h]
        self.assertFalse(check(h, State("標準")).pending)

    def test_unknown_short_only_needed_later(self):
        h = history(30, 10)
        h[-1] = replace(h[-1], reports=(replace(h[-1].reports[0], short=None),))
        self.assertTrue(check(h).pending)
        self.assertFalse(check(h, State("標準")).pending)

    def test_ratio_weighted_by_report_count(self):
        h = history()
        h[-1] = replace(h[-1], reports=tuple(Report(f"x{i}", ("a",), False, True, False)
                                            for i in range(5)))
        self.assertFalse(check(h).pending)  # 18 / 23, despite 9 out of 10 sessions

    def test_duplicate_day(self):
        h = history()
        h[-1] = replace(h[-1], day=h[-2].day)
        self.assertFalse(check(h).pending)

    def test_unknowns_and_duplicate_ids(self):
        h = history()
        for last in [replace(h[-1], day=None), replace(h[-1], key=h[0].key),
                     replace(h[-1], reports=h[0].reports),
                     replace(h[-1], reports=(replace(h[-1].reports[0], named=None),)),
                     replace(h[-1], reports=(replace(h[-1].reports[0], clear=None),))]:
            self.assertFalse(check(h[:-1] + [last]).pending)

    def test_incomplete(self):
        self.assertFalse(on_close(State(), history(), complete=False).pending)

    def test_trial_open_empty(self):
        h = history()
        for patch in [dict(trial=True), dict(closed=False), dict(reports=())]:
            self.assertFalse(check([replace(h[0], **patch)] + h[1:]).pending)
            self.assertEqual(check(h[:-1] + [replace(h[-1], **patch)]), State())

    def test_maintain_and_resume(self):
        s = answer(check(history()), "維持")
        self.assertFalse(check(history(11), s).pending)
        self.assertTrue(check(history(11), resume(s)).pending)

    def test_single_step_and_same_event(self):
        h = history(30, 10)
        s = answer(check(h), "自動")
        self.assertEqual(s.level, "標準")
        self.assertEqual(check(h, s), s)
        self.assertEqual(check(history(31, 10), s).level, "簡潔")

    def test_once_requires_consent_again(self):
        s = answer(check(history()), "移行")
        later = check(history(30, 10), s)
        self.assertEqual(later.level, "標準")
        self.assertTrue(later.pending)

    def test_no_implicit_consent(self):
        s = check(history(11), check(history()))
        self.assertEqual(s.level, "初級")
        self.assertTrue(s.pending)
        with self.assertRaises(ValueError):
            answer(s, "次のセット")

    def test_manual_clears_pending_or_auto(self):
        s = check(history())
        for state in [s, answer(s, "自動")]:
            changed = manual(state, "初級")
            self.assertEqual(changed.mode, "固定")
            self.assertFalse(changed.pending)
            self.assertEqual(check(history(30, 10), changed).level, "初級")
        self.assertEqual(manual(State(), "簡潔").level, "簡潔")

    def test_no_downgrade_after_gap(self):
        h = history(10, 1)
        h[-1] = replace(h[-1], day=date(2035, 1, 1))
        self.assertEqual(check(h, State("簡潔")).level, "簡潔")
        self.assertEqual(check(h, State("標準")).level, "標準")

    def test_invalid_transition(self):
        with self.assertRaises(ValueError):
            answer(State(), "自動")
        with self.assertRaises(ValueError):
            manual(State(), "上級者")
