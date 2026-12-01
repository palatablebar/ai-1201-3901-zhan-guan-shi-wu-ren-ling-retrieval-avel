from bisect import bisect_right
from dataclasses import dataclass

from ..model import ContractError, number, sequence
from .contracts import Cohort, observation_value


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


def pick_route(request, observations, limits):
    return Cohort()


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
        return policy.baseline, reason
    if evidence.get('method') not in {'manual', 'instrument'}:
        return min(policy.baseline, .5), 'UNVERIFIED_PROOF'
    calibrated = curve.map(seen)
    calibrated, rejected = review_bias(calibrated,evidence)
    if rejected:
        return policy.baseline, rejected
    supporting = evidence.get('supports', 1)
    if type(supporting) is not int or not 1 <= supporting <= 100:
        return policy.baseline, 'BAD_SUPPORT_COUNT'
    return (calibrated*supporting + policy.baseline*2)/(supporting+2), 'CALIBRATED_PROOF'
