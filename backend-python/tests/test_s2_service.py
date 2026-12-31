"""只生成相对秒和临时来源标识，不启动平台或读取患者库。"""
from copy import deepcopy
from itertools import permutations
from secrets import token_hex
import unittest

from app.service_timeline import assign, timeline


def start(at, code, **changes):
    event = dict(kind="service", code=code, seconds=at, value="START",
                 batch=token_hex(8), table="events", line=2, source=token_hex(6))
    return {**event, **changes}


class ServiceTest(unittest.TestCase):
    def test_boundaries_and_return_do_not_depend_on_input_order(self):
        a, b, c = start(0, "CARD"), start(13, "OTHER"), start(26, "CARD")
        for order in permutations([a, b, c]):
            events = list(order)
            original = deepcopy(events)
            blocks = timeline(events, 40)
            self.assertEqual(blocks, [
                dict(start=0, end=13, endInclusive=False, code="CARD", event=a),
                dict(start=13, end=26, endInclusive=False, code="OTHER", event=b),
                dict(start=26, end=40, endInclusive=True, code="CARD", event=c)])
            for at in range(-1, 42):
                status, event = assign(events, 40, at)
                if not 0 <= at <= 40:
                    self.assertEqual((status, event), ("outside", None))
                else:
                    self.assertEqual(status, "matched")
                    self.assertIs(event, a if at < 13 else b if at < 26 else c)
            self.assertEqual(events, original)

    def test_only_service_start_counts(self):
        first = start(0, "OTHER")
        ignored = [start(0, "CARD", kind="diagnosis"), start(5, "CARD", value="END"),
                   start(None, "RXA", kind="treatment"), start(-1, "CARD", value="start"), {}]
        self.assertEqual(assign(ignored, 8, 8), ("unknown", None))
        self.assertEqual(assign(ignored + [first], 8, 8), ("matched", first))
        self.assertEqual(timeline([first] + ignored, 8), timeline([first], 8))

    def test_discharge_transition_and_zero_duration(self):
        a, b = start(0, "OTHER"), start(5, "CARD")
        for events, duration, expected in (([a], 0, a), ([b, a], 5, b)):
            self.assertEqual(assign(events, duration, duration), ("matched", expected))
            self.assertEqual(timeline(events, duration)[-1],
                             dict(start=duration, end=duration, endInclusive=True,
                                  code=expected["code"], event=expected))
            self.assertEqual(assign(events, duration, duration + 1), ("outside", None))

    def test_missing_anchor_or_time_or_service_does_not_guess(self):
        a = start(0, "CARD")
        for events in ([], [start(1, "OTHER")], [a, start(None, "OTHER")],
                       [a, start(3, "")], [a, start(1, None)], [a, start(2.5, "OTHER")]):
            self.assertEqual(timeline(events, 9), [])
            for at in (0, 2, 9):
                self.assertEqual(assign(events, 9, at), ("unknown", None))
        self.assertEqual(timeline([a], None), [])
        for duration, at in ((None, 6), (9, None), (0, False), (7, "3")):
            self.assertEqual(assign([a], duration, at), ("unknown", None))

    def test_conflicting_start_or_range_rejects_entire_stay(self):
        a, b = start(0, "CARD"), start(3, "OTHER")
        for extra in (start(0, "OTHER"), start(3, "CARD"), start(3, "OTHER"),
                      start(-1, "CARD"), start(10, "CARD")):
            for order in permutations([a, b, extra]):
                self.assertEqual(timeline(order, 9), [])
                for at in (0, 3, 9):
                    self.assertEqual(assign(order, 9, at), ("conflict", None))
        self.assertEqual(assign([a], -1, 0), ("conflict", None))
        self.assertEqual(timeline([a], -1), [])

    def test_conflict_priority_is_stable(self):
        events = [start(0, "CARD"), start(None, "OTHER"), start(0, "OTHER")]
        for order in permutations(events):
            self.assertEqual(assign(order, 5, 0), ("conflict", None))
            self.assertEqual(assign(order, 5, None), ("unknown", None))
            self.assertEqual(assign(order, 5, 6), ("outside", None))
        self.assertEqual(assign([], 3, -1), ("outside", None))

    def test_split_in_same_department_preserves_evidence(self):
        a, b = start(0, "CARD"), start(7, "CARD", table="增量", line=0)
        self.assertIs(assign([b, a], 9, 7)[1], b)
        self.assertEqual(len(timeline([a, b], 9)), 2)


if __name__ == "__main__":
    unittest.main()
