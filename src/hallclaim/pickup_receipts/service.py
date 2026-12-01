from collections import Counter
from contextlib import contextmanager
import fcntl
import json
from pathlib import Path
import os
from tempfile import NamedTemporaryFile

from ..model import Conflict, ContractError, Missing, encoded
from .contracts import Exposure


class Register:
    def __init__(self, path):
        self.path = Path(path).with_suffix('.json')
        self.path.parent.mkdir(parents=True,exist_ok=True)
        self.lock = self.path.with_suffix('.mutex')

    @contextmanager
    def update(self, write=False):
        with self.lock.open('a') as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX if write else fcntl.LOCK_SH)
            content = json.loads(self.path.read_bytes()) if self.path.exists() else {'runs':{},'events':{}}
            yield content
            if write:
                self.flush(content)

    def flush(self, data):
        staged = None
        try:
            with NamedTemporaryFile(mode='wb',dir=self.path.parent,delete=False) as outgoing:
                staged = Path(outgoing.name)
                outgoing.write(encoded(data).encode())
                outgoing.flush()
                os.fsync(outgoing.fileno())
            staged.replace(self.path)
            directory = os.open(self.path.parent, os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            if staged is not None:
                staged.unlink(missing_ok=True)


def records(contents, epoch):
    return contents['runs'].get(str(epoch),{})


def match(known, request):
    if not known:
        return None
    if known['signature'] != request.request_hash:
        raise Conflict('REUSED_REQUEST_ID')
    return known['summary']


class Receipts:
    def __init__(self, source):
        self.register = Register(source)

    def replay(self, request):
        with self.register.update() as contents:
            return match(records(contents,request.epoch).get(request.request_id), request)

    def save(self, request, segment, result):
        with self.register.update(write=True) as contents:
            era = contents['runs'].setdefault(str(request.epoch), {})
            known = match(era.get(request.request_id), request)
            if known is not None:
                return known
            output = result | {'run':request.request_id,'epoch':request.epoch,'version':request.version}
            era[request.request_id] = {'signature':request.request_hash,'at':request.at,
                                       'route':segment,'summary':output,'outcome':None}
            return output

    def record_outcome(self, data):
        feedback = Exposure.parse(data)
        with self.register.update(write=True) as contents:
            start = records(contents,feedback.epoch).get(feedback.run)
            if start is None:
                raise Missing('EXPOSURE_NOT_FOUND')
            if feedback.at < start['at']:
                raise ContractError('OUTCOME_PRECEDES_REQUEST')
            info = dict(event=feedback.event,run=feedback.run,epoch=feedback.epoch,at=feedback.at,
                        failed=feedback.failed,route=start['route'])
            existed = contents['events'].get(feedback.event)
            if existed is not None and existed != info:
                raise Conflict('OUTCOME_ALREADY_RECORDED')
            if start['outcome'] is not None and start['outcome'] != feedback.event:
                raise Conflict('OUTCOME_ALREADY_RECORDED')
            contents['events'][feedback.event] = info
            start['outcome'] = feedback.event
        return {'event':feedback.event,'route':info['route'],'duplicate':existed is not None}

    def observations(self, epoch, first, last):
        result = {}
        with self.register.update() as contents:
            for receipt in contents['events'].values():
                if receipt['epoch'] != epoch or not first <= receipt['at'] < last:
                    continue
                lane = result.setdefault(receipt['route'], {'total':0,'failed':0})
                lane['total'] += 1
                lane['failed'] += int(receipt['failed'])
        return result

    def summary(self, epoch):
        with self.register.update() as contents:
            current = records(contents,epoch)
            lanes = Counter(entry['route'] for entry in current.values())
            reasons = Counter()
            for entry in current.values():
                reasons.update(entry['summary'].get('filtered',{}))
            return {'routes':dict(lanes),'filtered':dict(reasons),'requests':len(current)}

    def recall_decision(self, epoch, run):
        with self.register.update() as contents:
            entry = records(contents,epoch).get(run)
            if entry is None:
                raise Missing('RUN_NOT_FOUND')
            return dict(run=run,epoch=epoch,at=entry['at'],route=entry['route'],response=entry['summary'])

    def timeline(self, epoch, after, limit):
        with self.register.update() as contents:
            latest = sorted((row['at'],key,row['route']) for key,row in records(contents,epoch).items() if row['at']>=after)
        return [{'at':seen,'route':lane,'run':key} for seen,key,lane in latest[:limit]]
