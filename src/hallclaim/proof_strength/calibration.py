from bisect import bisect_right
from dataclasses import dataclass

from ..model import ContractError, number, sequence
from .contracts import Cohort, RoutingPolicy, observation_value


@dataclass(frozen=True)
class Curve:
    marks: tuple
    weights: tuple

    def map(self, confidence):
        position = bisect_right(self.marks, confidence)
        if position >= len(self.marks):
            return self.weights[-1]
        if position == 0:
            return self.weights[0]
        x0, x1 = self.marks[position-1:position+1]
        y0, y1 = self.weights[position-1:position+1]
        return y0 + (y1-y0)*(confidence-x0)/(x1-x0)


def configure(policy):
    grid = policy.source.get('curve', [[0, .15], [.35, .42], [.82, .71], [1, .97]])
    marks, weights = [], []
    for pair in sequence(grid, 'curve', 20):
        if not isinstance(pair, list) or len(pair) != 2:
            raise ContractError('BAD_CURVE_POINT')
        x, y = number(pair[0], 'input probability'), number(pair[1], 'observed rate')
        if marks and (x <= marks[-1] or y < weights[-1]):
            raise ContractError('NON_MONOTONE_CURVE')
        marks.append(x)
        weights.append(y)
    if len(marks) < 2 or (marks[0], marks[-1]) != (0, 1):
        raise ContractError('CURVE_MUST_COVER_UNIT_INTERVAL')
    return Curve(tuple(marks), tuple(weights))


def pick_route(request, observations, limits, routing=None):
    # 当班错领率按窗口内全部通道的去重回执汇总；晚于查询时刻的回执在进入前已被排除。
    seen = sum(lane['total'] for lane in observations.values())
    failed = sum(lane['failed'] for lane in observations.values())
    if routing is None:
        routing = RoutingPolicy.parse({})
    if seen < routing.minimum_sample:
        return Cohort(lane='standard', reason='INSUFFICIENT_SAMPLE', observed=seen, failed=failed,
                      error_rate=round(failed / seen, 7) if seen else None,
                      threshold=routing.error_threshold, minimum_sample=routing.minimum_sample,
                      new_item_window=routing.new_item_window, guarded_cap=routing.guarded_cap)
    rate = failed / seen
    if rate > routing.error_threshold:
        return Cohort(lane='guarded', reason='ERROR_RATE_BREACH', observed=seen, failed=failed,
                      error_rate=round(rate, 7), threshold=routing.error_threshold,
                      minimum_sample=routing.minimum_sample, new_item_window=routing.new_item_window,
                      guarded_cap=routing.guarded_cap)
    return Cohort(lane='standard', reason='RATE_WITHIN_TOLERANCE', observed=seen, failed=failed,
                  error_rate=round(rate, 7), threshold=routing.error_threshold,
                  minimum_sample=routing.minimum_sample, new_item_window=routing.new_item_window,
                  guarded_cap=routing.guarded_cap)


def is_new_item(row, request, cohort):
    window = cohort.new_item_window
    if window <= 0:
        return False
    return request.at - row['starts'] <= window


def review_bias(probability, proof):
    audit = proof.get('audit')
    if audit is None:
        return probability, None
    if not isinstance(audit,dict):
        return probability,'BAD_AUDIT_FORMAT'
    checked = audit.get('checked')
    endorsed = audit.get('endorsed')
    if type(checked) is not int or type(endorsed) is not int or not 0<=endorsed<=checked or checked>100000:
        return probability,'BAD_AUDIT_COUNTS'
    if checked==0:
        return probability,'EMPTY_AUDIT'
    corrected = (endorsed+2*probability)/(checked+2)
    return min(probability, corrected),None


def weight(row, request, cohort, policy, curve):
    evidence = row['attributes'].get('proof')
    seen, reason = observation_value(evidence, at=request.at, history=policy.history)
    if seen is None:
        value = policy.baseline
    elif evidence.get('method') not in {'manual', 'instrument'}:
        # 未核验或过期记录的权重不得高于同等有效证明。
        value = min(policy.baseline, .5)
        reason = 'UNVERIFIED_PROOF'
    else:
        calibrated = curve.map(seen)
        calibrated, rejected = review_bias(calibrated, evidence)
        if rejected:
            value = policy.baseline
            reason = rejected
        else:
            supporting = evidence.get('supports', 1)
            if type(supporting) is not int or not 1 <= supporting <= 100:
                value = policy.baseline
                reason = 'BAD_SUPPORT_COUNT'
            else:
                value = (calibrated*supporting + policy.baseline*2)/(supporting+2)
                reason = 'CALIBRATED_PROOF'
    # 通道切换后压住权重挡住批量误领，但放行刚入库、佐证少却可靠的新物。
    # 保护只对有效校准证明生效；未来、过期或未核验等失效原因必须原样保留，
    # 压制仅下调权重而不替换其来源标记。
    if cohort.guarded:
        if reason == 'CALIBRATED_PROOF' and is_new_item(row, request, cohort):
            return value, 'NEW_ITEM_PROTECTED'
        if value > cohort.guarded_cap:
            value = cohort.guarded_cap
            if reason == 'CALIBRATED_PROOF':
                reason = 'GUARDED_WEIGHT_CAP'
    return value, reason
