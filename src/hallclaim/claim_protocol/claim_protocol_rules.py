from dataclasses import dataclass
from difflib import SequenceMatcher
from math import fsum
import re
import unicodedata

from ..model import ContractError, integer, mapping, number, sequence, strings
from .contracts import ItemAssessment


@dataclass(frozen=True)
class Verification:
    detail_weights: dict
    min_agreement: float
    service_lag: int
    conflict_cost: float


def canonical(value):
    norm = unicodedata.normalize('NFKC', value).casefold()
    return ''.join(re.findall(r'[^\W_]', norm))


def settings(raw):
    fallback = {'colour': 1, 'engraving': 3, 'material': 1}
    factors = mapping(raw.get('detail_weights', fallback), 'detail_weights')
    return Verification({key:number(val,key,.1,20) for key,val in factors.items()},
                        number(raw.get('min_agreement', .42),'min agreement'),
                        integer(raw.get('handover_slack', 1800),'handover slack',0,86400),
                        number(raw.get('conflict_cost', .36),'conflict cost'))


def collect_marks(record, permitted):
    source = mapping(record.get('appearance',{}),'appearance')
    result = {}
    for field, alternatives in source.items():
        if field not in permitted:
            continue
        result[field] = tuple(mark for item in strings(alternatives,field,12) if (mark := canonical(item)))
    return result


def agreement(provided, recorded, weights):
    matches, disagreements = [], []
    numerator, denominator = [], []
    for detail, raw in provided.items():
        if detail not in weights or detail not in recorded:
            continue
        mark = canonical(raw)
        if not mark:
            continue
        comparisons = [SequenceMatcher(None,mark,entry,autojunk=False).ratio() for entry in recorded[detail]]
        quality = max(comparisons,default=0)
        (matches if quality >= .8 else disagreements).append(detail)
        denominator.append(weights[detail])
        numerator.append(weights[detail]*quality)
    total = fsum(denominator)
    return fsum(numerator)/total if total else None, matches, disagreements


def crosses_handover(when, custody, settings):
    if not custody:
        return False
    seen = integer(custody.get('found'), 'found time')
    station_open = integer(custody.get('counter_opens',seen),'counter arrival')
    if not seen <= station_open:
        raise ContractError('COUNTER_BEFORE_DISCOVERY')
    reported = integer(when,'loss time')
    return reported > seen+settings.service_lag or station_open > reported+86400


def evidence_window(raw, at):
    claims = raw.get('notifications')
    if claims is None:
        return None
    log = sequence(claims,'ownership notices',42)
    previous = {}
    for mark in log:
        receipt = mapping(mark,'ownership notice')
        stamp = integer(receipt.get('at'),'notice time')
        if stamp>at:
            continue
        category = receipt.get('type')
        if category not in ('tag_confirmed','custody_warning','warning_cleared'):
            continue
        if category in previous:
            previous[category] = max(previous[category],stamp)
        else:
            previous[category] = stamp
    latest_notice = previous.get('custody_warning',-1)
    rectified = previous.get('warning_cleared',-1)
    claimed = previous.get('tag_confirmed',-1)
    return {'assignment_blocked':latest_notice>rectified,'label_confirmed':claimed>latest_notice,
            'recorded_notices':len(previous)}


def counter_instruction(labels, yes, no, revision):
    missing = set(labels)-yes-no
    required = ('engraving','material','colour')
    priority = [field for field in required if field in missing]
    if no:
        status = 'cross_check_disagreement'
    elif priority:
        status = 'request_another_mark'
    else:
        status = 'ready_for_manual_handback'
    return {'status':status,'verify_next':priority,'item_revision':revision}


def check(row, request, rule, route):
    inventory = row['attributes']
    if request.facets.get('lost_at'):
        try:
            epoch = int(request.facets['lost_at'])
        except ValueError:
            return ItemAssessment.refuse('BAD_LOSS_TIME')
        if crosses_handover(epoch, mapping(inventory.get('custody',{}),'custody'), rule):
            return ItemAssessment.refuse('CUSTODY_INTERVAL_CONFLICT')
    observation = evidence_window(inventory,request.at)
    if observation and observation['assignment_blocked']:
        return ItemAssessment.refuse('HANDOVER_WARNING_UNRESOLVED')
    labels = collect_marks(inventory,rule.detail_weights)
    score, good, bad = agreement(request.facets,labels,rule.detail_weights)
    if score is None:
        return ItemAssessment(details={'verification':'counter_identity_check','agreeing_fields':[]})
    if score < rule.min_agreement and 'engraving' in bad:
        return ItemAssessment.refuse('IDENTIFYING_MARK_CONFLICT')
    quality = max(.18, .85 + .36*score - rule.conflict_cost*len(bad))
    workflow = counter_instruction(labels,set(good),set(bad),row['revision'])
    if observation and observation['label_confirmed']:
        quality = min(1.2,quality+.05)
    return ItemAssessment(quality, {'verification':'marks_compared','agreeing_fields':sorted(good),
                                    'conflicting_fields':sorted(bad),'handover':workflow})
