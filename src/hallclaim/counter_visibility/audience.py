from dataclasses import dataclass

from ..model import ContractError, identifier, mapping, sequence, strings
from .contracts import Window


@dataclass(frozen=True)
class Grant:
    region: str
    roles: tuple
    operation: str
    span: Window


def compile_rules(settings):
    instructions = {}
    for raw in sequence(settings.get('audiences', []), 'audiences', 80):
        rule = mapping(raw, 'audience declaration')
        code = identifier(rule.get('code'), 'audience code')
        mode = rule.get('decision')
        if mode not in ('include', 'exclude'):
            raise ContractError('BAD_AUDIENCE_DECISION')
        grant = Grant(identifier(rule.get('region','all'), 'region'), strings(rule.get('roles', []), 'roles'),
                      mode, Window.parse(rule.get('window', [0, 2**53-1])))
        instructions.setdefault(code, []).append(grant)
    return instructions


def is_relevant(grant, request):
    if grant.region != 'all' and grant.region != request.region:
        return False
    if not grant.span.includes(request.at):
        return False
    return not grant.roles or set(grant.roles).issubset(request.roles)


def authentication_required(attribute, request):
    escort = attribute.get('delegations')
    if escort is None:
        return False
    invitations = sequence(escort,'delegations',30)
    for raw in invitations:
        order = mapping(raw,'delegation')
        principal = identifier(order.get('principal'),'delegate principal')
        if principal != request.actor:
            continue
        gap = Window.parse(order.get('window',[0,2**53-1]))
        channel = order.get('region','all')
        if gap.includes(request.at) and channel in ('all',request.region):
            return False
    return True


def evaluate(row, request, rules):
    source = row['attributes']
    label = source.get('audience')
    if authentication_required(source,request):
        return 'AUDIENCE_DENIED'
    restricted_to = source.get('owners')
    if restricted_to is not None and request.actor not in strings(restricted_to, 'owners', 30):
        return 'AUDIENCE_DENIED'
    if label is None:
        return None
    code = identifier(label, 'audience')
    applicable = [grant for grant in rules.get(code, ()) if is_relevant(grant, request)]
    if not applicable:
        return 'AUDIENCE_DENIED'
    if any(grant.operation == 'exclude' for grant in applicable):
        return 'AUDIENCE_DENIED'
    return None


def reference_check(allowed, request, key, revision):
    row = allowed.get(key)
    return bool(row and row['revision'] == revision and Window(row['starts'], row['ends']).includes(request.at))
