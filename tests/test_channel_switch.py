from dataclasses import replace

from hallclaim.proof_strength.calibration import pick_route, weight
from hallclaim.proof_strength.contracts import Cohort, RoutingPolicy, SignalPolicy
from hallclaim.proof_strength.calibration import configure
from hallclaim.claim_choices.service import choose_with_metrics
from hallclaim.model import Candidate, Request, record
from tests.fixture import Base, QUERY, REGISTRY, SAMPLE


def routing(**overrides):
    body = dict(error_threshold=.25, minimum_sample=8, new_item_window=3600, guarded_cap=.5)
    body.update(overrides)
    return RoutingPolicy.parse({'routing': body})


def lane_stats(total, failed):
    return {'standard': {'total': total, 'failed': failed}}


class TestRoutingDecision(Base):
    def setUp(self):
        super().setUp()
        self.request = Request.parse(QUERY)
        self.policy = RoutingPolicy.parse({})
        self.limits = configure(SignalPolicy.parse({'signal': {}}))

    def test_below_minimum_sample_keeps_standard_lane(self):
        cohort = pick_route(self.request, lane_stats(7, 7), self.limits, self.policy)
        self.assertEqual(cohort.lane, 'standard')
        self.assertEqual(cohort.reason, 'INSUFFICIENT_SAMPLE')
        self.assertEqual(cohort.observed, 7)
        self.assertFalse(cohort.guarded)

    def test_rate_within_tolerance_keeps_standard_lane(self):
        cohort = pick_route(self.request, lane_stats(8, 2), self.limits, self.policy)
        self.assertEqual(cohort.lane, 'standard')
        self.assertEqual(cohort.reason, 'RATE_WITHIN_TOLERANCE')
        self.assertAlmostEqual(cohort.error_rate, .25)

    def test_breach_switches_to_guarded_lane(self):
        cohort = pick_route(self.request, lane_stats(8, 3), self.limits, self.policy)
        self.assertEqual(cohort.guarded, True)
        self.assertEqual(cohort.lane, 'guarded')
        self.assertEqual(cohort.reason, 'ERROR_RATE_BREACH')
        self.assertEqual((cohort.observed, cohort.failed), (8, 3))
        self.assertAlmostEqual(cohort.error_rate, .375)

    def test_observations_are_pooled_across_lanes(self):
        stats = {'standard': {'total': 4, 'failed': 2}, 'guarded': {'total': 4, 'failed': 1}}
        cohort = pick_route(self.request, stats, self.limits, self.policy)
        self.assertEqual(cohort.observed, 8)
        self.assertEqual(cohort.failed, 3)
        self.assertTrue(cohort.guarded)


class TestGuardedWeights(Base):
    def setUp(self):
        super().setUp()
        self.publish()
        self.request = Request.parse(QUERY)
        self.signal = SignalPolicy.parse(self.desk.catalog.read().policy)
        self.curve = configure(self.signal)
        self.standard = Cohort()
        self.guarded = Cohort(lane='guarded', reason='ERROR_RATE_BREACH', new_item_window=0,
                              guarded_cap=.5, observed=8, failed=3, threshold=.25, minimum_sample=8)
        self.guarded_fresh = replace(self.guarded, new_item_window=3600)

    def signal_weight(self, row, cohort):
        value, origin = weight(record(row), self.request, cohort, self.signal, self.curve)
        return value, origin

    def test_established_item_is_capped_in_guarded_lane(self):
        normal_value, normal_origin = self.signal_weight(SAMPLE, self.standard)
        guarded_value, guarded_origin = self.signal_weight(SAMPLE, self.guarded)
        self.assertEqual(normal_origin, 'CALIBRATED_PROOF')
        self.assertGreater(normal_value, .5)
        self.assertEqual(guarded_origin, 'GUARDED_WEIGHT_CAP')
        self.assertAlmostEqual(guarded_value, .5)
        self.assertLess(guarded_value, normal_value)

    def test_newly_intaken_item_keeps_its_trust(self):
        fresh = SAMPLE | {'starts': self.request.at - 200, 'ends': self.request.at + 4000}
        normal_value, _ = self.signal_weight(fresh, self.standard)
        guarded_value, guarded_origin = self.signal_weight(fresh, self.guarded_fresh)
        self.assertEqual(guarded_origin, 'NEW_ITEM_PROTECTED')
        self.assertAlmostEqual(guarded_value, normal_value)
        self.assertGreater(guarded_value, .5)

    def test_weak_new_item_below_cap_is_not_inflated(self):
        fresh = SAMPLE | {'starts': self.request.at - 10, 'ends': self.request.at + 4000,
                          'attributes': {}}
        normal_value, normal_origin = self.signal_weight(fresh, self.standard)
        guarded_value, guarded_origin = self.signal_weight(fresh, self.guarded_fresh)
        # 无证明条目保留失效原因，新物保护不生效；压制只把权重限制在封顶，绝不抬升。
        self.assertEqual(normal_origin, 'MALFORMED_SIGNAL')
        self.assertEqual(guarded_origin, 'MALFORMED_SIGNAL')
        self.assertEqual(guarded_value, .5)
        self.assertLessEqual(guarded_value, normal_value)

    def test_expired_or_unverified_proof_stays_below_valid_record(self):
        unverified = SAMPLE | {'attributes': {'proof': {'value': .99, 'observed_at': 11999,
                                                        'method': 'unknown'}}}
        expired = SAMPLE | {'attributes': {'proof': {'value': .99, 'observed_at': 12000 - 43200 - 1,
                                                     'method': 'manual'}}}
        valid_value, _ = self.signal_weight(SAMPLE, self.standard)
        for weak in (unverified, expired):
            weak_value, _ = self.signal_weight(weak, self.standard)
            self.assertLess(weak_value, valid_value)
            guarded_value, _ = self.signal_weight(weak, self.guarded_fresh)
            self.assertLessEqual(guarded_value, .5)

    def test_future_proof_never_participates(self):
        future = SAMPLE | {'starts': self.request.at - 10, 'ends': self.request.at + 4000,
                          'attributes': {'proof': {'value': 1, 'observed_at': self.request.at + 1,
                                                    'method': 'manual'}}}
        _, origin = self.signal_weight(future, self.guarded_fresh)
        self.assertEqual(origin, 'FUTURE_SIGNAL')


class TestGuardedDisplay(Base):
    def setUp(self):
        super().setUp()
        self.publish()
        self.snapshot = self.desk.catalog.read()
        self.request = Request.parse(QUERY)
        row = record(SAMPLE)
        self.hit = Candidate(row['key'], row, 1.0)

    def select(self, cohort):
        return choose_with_metrics(self.snapshot, self.request, cohort, [self.hit])

    def test_guarded_lane_forces_manual_hold_on_every_card(self):
        standard = self.select(Cohort())
        guarded = self.select(Cohort(lane='guarded', reason='ERROR_RATE_BREACH'))
        self.assertEqual(standard['decision'], 'SUGGESTED')
        self.assertEqual(standard['items'][0]['verification_code'], 'READY_FOR_REVIEW')
        self.assertEqual(guarded['decision'], 'NEEDS_REVIEW')
        self.assertEqual(guarded['items'][0]['verification_code'], 'MANUAL_HOLD')
        self.assertEqual(guarded['verification']['routing_lane'], 'guarded')
        self.assertEqual(guarded['verification']['channel_switch']['observed'], 0)
        # 候选卡仍然交付，没有被通道切换吞掉。
        self.assertEqual([item['key'] for item in guarded['items']], ['first'])


class TestChannelSwitchFlow(Base):
    QUERY_AT = 12000
    OUTCOME_AT = 12100
    SWITCH_AT = 12200

    def run_claim(self, name, at=None):
        return self.desk.find(QUERY | {'request_id': name, 'at': self.QUERY_AT if at is None else at})

    def settle_shift(self, prefix, failed_indices, total=8, at=None, epoch=None):
        if epoch is None:
            epoch = self.desk.catalog.read().epoch
        for index in range(1, total + 1):
            run_id = f'{prefix}-{index}'
            self.desk.receipts.record_outcome({'event': f'evt-{prefix}-{index}', 'run': run_id,
                                               'epoch': epoch,
                                               'at': self.OUTCOME_AT if at is None else at,
                                               'failed': index in failed_indices})

    def test_breach_then_guarded_then_recovery_uses_only_timely_receipts(self):
        self.publish()
        first = self.run_claim('run-1')
        self.assertEqual(first['route'], 'standard')
        for index in range(2, 9):  # 8 个已决请求，达到最小样本
            self.run_claim(f'run-{index}')
        # 8 条回执：3 次错领 -> 37.5% 越界。
        self.settle_shift('run', {1, 2, 3})
        # 切换查询时刻晚于回执时刻，回执进入观测窗口；晚于该时刻的回执仍被排除。
        switched = self.run_claim('run-guarded', at=self.SWITCH_AT)
        self.assertEqual(switched['route'], 'guarded')
        self.assertEqual(switched['route_reason'], 'ERROR_RATE_BREACH')
        self.assertEqual(switched['channel']['observed'], 8)
        self.assertEqual(switched['channel']['failed'], 3)
        self.assertTrue(switched['items'])
        self.assertTrue(all(item['verification_code'] == 'MANUAL_HOLD' for item in switched['items']))

    def test_late_receipt_cannot_move_the_current_channel(self):
        self.publish()
        epoch = self.desk.catalog.read().epoch
        for index in range(1, 9):
            self.run_claim(f'timely-{index}')
        # 回执时刻晚于下一次查询时刻，不得参与当次通道裁决。
        self.desk.receipts.record_outcome({'event': 'late-1', 'run': 'timely-1', 'epoch': epoch,
                                           'at': 13000, 'failed': True})
        answer = self.run_claim('after-late', at=12200)
        self.assertEqual(answer['channel']['observed'], 0)
        self.assertEqual(answer['route'], 'standard')
        self.assertEqual(answer['route_reason'], 'INSUFFICIENT_SAMPLE')

    def test_newly_published_item_is_protected_after_switch(self):
        # 收紧新物窗口：仅刚入库的 newcomer 受保护，旧物 first 仍被压制。
        policy = replace_policy(REGISTRY['policy'], new_item_window=200)
        fresh_row = dict(SAMPLE, key='newcomer', revision=1, title='梅厅雨伞新到登记',
                         starts=12050, ends=16000,
                         attributes={'proof': {'observed_at': 12080, 'value': .99,
                                               'method': 'manual', 'supports': 8},
                                     'entity': 'counter-9'})
        self.desk.catalog.promote({**REGISTRY,
                                   'records': [*REGISTRY['records'], fresh_row],
                                   'policy': policy})
        for index in range(1, 9):
            self.run_claim(f'shift-{index}')
        self.settle_shift('shift', {1, 2, 3})
        answer = self.run_claim('protected', at=self.SWITCH_AT)
        self.assertEqual(answer['route'], 'guarded')
        cards = {item['key']: item for item in answer['items']}
        self.assertIn('newcomer', cards)
        self.assertIn('first', cards)
        newcomer = cards['newcomer']
        established = cards['first']
        self.assertGreater(newcomer['score'], established['score'])
        origins = {piece['origin'] for piece in newcomer['evidence'] if piece['type'] == 'signal'}
        self.assertIn('NEW_ITEM_PROTECTED', origins)
        old_origins = {piece['origin'] for piece in established['evidence'] if piece['type'] == 'signal'}
        self.assertIn('GUARDED_WEIGHT_CAP', old_origins)
        self.assertEqual(newcomer['verification_code'], 'MANUAL_HOLD')


def replace_policy(policy, **routing_overrides):
    updated = dict(policy)
    updated['routing'] = routing_overrides
    return updated
