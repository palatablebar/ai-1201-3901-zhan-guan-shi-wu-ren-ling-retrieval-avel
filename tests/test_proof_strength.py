from dataclasses import replace

from hallclaim.proof_strength.service import distribution
from hallclaim.model import Candidate, Request, record
from tests.fixture import Base, QUERY, SAMPLE


class TestSignal(Base):
    def setUp(self):
        super().setUp()
        self.publish()
        self.snapshot = self.desk.catalog.read()
        self.query = Request.parse(QUERY)
        self.hit = Candidate('first', record(SAMPLE), 1.0)

    def decision(self, row=None, request=None, stats=None):
        item = self.hit if row is None else replace(self.hit, row=record(row))
        return distribution(self.snapshot, request or self.query, [item], stats or {})

    def test_provenance_count_is_exact(self):
        _, results, info = self.decision()
        self.assertEqual(info.count, 1)
        self.assertEqual(sum(info.origins.values()), 1)
        self.assertEqual(info.mass, round(results[0].signal, 7))

    def test_empty_pool_keeps_finite_mass(self):
        _, entries, summary = distribution(self.snapshot, self.query, [], {})
        self.assertEqual(entries, [])
        self.assertEqual(summary.mass, 0)
        self.assertEqual(summary.fallback, 0)

    def test_bad_signals_leave_usable_candidate(self):
        _, rows, summary = self.decision(SAMPLE | {'attributes': {}})
        self.assertGreater(rows[0].signal, 0)
        self.assertEqual(summary.count, 1)

    def test_candidate_invariance_in_mixed_batch(self):  # TRAP-53
        _, alone, _ = self.decision()
        second = replace(self.hit, key='others', relevance=0.1, row=record(SAMPLE | {'attributes': {}}))
        _, batch, _ = distribution(self.snapshot, self.query, [second, self.hit], {})
        self.assertEqual(alone[0], batch[1])

    def test_calibration_references_interpolation(self):  # TRAP-44

        from hallclaim.proof_strength.calibration import configure
        from hallclaim.proof_strength.contracts import SignalPolicy
        curve = configure(SignalPolicy(.72, 100))
        point = .58
        expected = .42 + (.71-.42)*(point-.35)/(.82-.35)
        self.assertAlmostEqual(curve.map(point), expected)
        data = SAMPLE | {'attributes': {'proof':{'value': .99, 'observed_at':11999, 'method':'unknown'}}}
        _, hits, stat = self.decision(data)
        self.assertEqual(stat.origins, {'UNVERIFIED_PROOF':1})
        self.assertLessEqual(hits[0].signal, .5)

    def test_future_proof_excluded(self):  # TRAP-42
        data = SAMPLE | {'attributes': {'proof':{'value':1, 'observed_at':12001,'method':'manual'}}}
        self.assertEqual(self.decision(data)[2].origins, {'FUTURE_SIGNAL':1})
