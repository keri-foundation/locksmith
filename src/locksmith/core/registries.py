"""Publish registry evidence and verify observer replies against the wallet KEL."""
import json
import uuid
from collections import ChainMap
from heapq import nsmallest
from itertools import chain
from time import monotonic

from hio.base import doing
from PySide6.QtCore import QUrl
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest
from keri import kering
from keri.acdc import Registrar, messaging, regeventing
from keri.app import querying
from keri.app.habbing import GroupHab
from keri.app.httping import CESR_CONTENT_TYPE
from keri.core import Blinder, Diger, Number, Saider, SerderACDC, SerderKERI, Structor, eventing
from keri.help import helping

from locksmith.core import sedi
from locksmith.core.credentialing import CredentialUpdateDoer
from locksmith.core.receipting import LocksmithReceiptor, reverse_kel
from locksmith.db.basing import RegistryInclusion


# Each history reader yields after four milliseconds of local work.
ScanSeconds = 0.004


def _events(stream):
    """Read only complete V2 registry event bodies, with one inception first."""
    ims, events = bytearray(stream), []
    while ims:
        event = SerderACDC(raw=ims)
        if event.pvrsn != kering.Vrsn_2_0 or event.ilk != ('rip' if not events else 'bup'):
            raise kering.ValidationError('Expected a V2 registry inception followed by updates')
        if Number(numh=event.sad['n']).num != len(events):
            raise kering.ValidationError('Registry response must contain a complete ordered chain')
        events.append(event)
        del ims[:event.size]
    if not events:
        raise kering.ValidationError('The registry response is empty')
    return events


def restore_inclusions(vault):
    """Restore branches for native verification without replaying the observer's entire tree."""
    store = vault.rgy.store
    for (said,), saved in vault.db.inclusions.getTopItemIter():
        master = store.event(saved.master)
        updates = tuple(store.event(key) for key in saved.updates)
        if not master or not updates or None in updates:
            continue  # No proof is usable without the complete master history.
        blinder, = Blinder.extract(qb64=saved.blinder)
        vault.rgy.sitProofs[said] = regeventing.SitEventProof(
            path=tuple(part.data for part in Structor.extract(qb64=saved.path)),
            master=master, updates=updates, blinder=blinder)


def retain_inclusion(vault, said, proof):
    """Persist the verified branch and its references to the shared master history."""
    saved = RegistryInclusion(
        master=proof.master.said, updates=[update.said for update in proof.updates],
        path=Structor.enclose([Structor(data=part) for part in proof.path]).decode(),
        blinder=Blinder.enclose([proof.blinder]).decode())
    vault.db.inclusions.pin((said,), saved)
    vault.rgy.sitProofs[said] = proof


def ingest(vault, regk, stream, *, sit_proofs=None, copy_issuer=None):
    """Verify a registry chain before extending accepted local registry history.

    A response cannot replace accepted events or roll back the known head.
    Native TEL acceptance markers are written in order after full validation.
    An interrupted append leaves a verified prefix that a retry can complete.
    """
    events = _events(stream)
    if events[0].said != regk:
        raise kering.ValidationError('The observer returned a different registry')
    proofs = ChainMap(sit_proofs or {}, vault.rgy.sitProofs)
    if copy_issuer is not None:
        if events[0].israid != copy_issuer:
            raise kering.ValidationError('The registry issuer does not match the Offer.')
        if len(events) < 2 or not all(proofs.get(event.said) for event in events):
            raise kering.MissingChainError('Waiting for verified child registry inclusion.')
    state = regeventing.vet(rip=events[0], updates=events[1:], db=vault.hby.db, sitProofs=proofs)
    store = vault.rgy.store
    accepted = list(store.baser.tels.getAllItemIter(keys=regk))
    if accepted and max(sn for _, sn, _ in accepted) > state.sn:
        raise kering.ValidationError('The observer returned older registry history')
    for _, sn, said in accepted:
        if sn >= len(events) or said.qb64 != events[sn].said:
            raise kering.ValidationError(f'Conflicting registry history at sequence {sn}')
    for event, (sn, said) in zip(events, state.anchors, strict=True):
        store.putEvent(event)
        if proof := proofs.get(event.said):
            # Retain only this verified child branch and references to the shared master TEL.
            for body in (proof.master, *proof.updates):
                if not store.event(body.said):
                    store.putEvent(body)
            retain_inclusion(vault, event.said, proof)
        else:
            store.putAnchor(event.said, Number(num=sn), Diger(qb64=said))
        number = Number(numh=event.sad['n']).num
        if store.seqSaider(regk, number) is None:
            store.accept(regk, number, event)
    store.baser.heads.pin(keys=regk, val=Saider(qb64=state.said))
    return state


def _private_copies(vault, *, grants=None):
    """Block public lookup for pending children. Poll only for a matching Grant."""
    # A mailbox frame can arrive before its Grant. Only outbound queries require one.
    resolve = grants is None or bool(grants)
    targets = {}
    for _, batch in vault.db.bulk.getTopItemIter():
        admit = (vault.hby.db.exns.get((batch.admit,))
                 if resolve and batch.active and batch.admit else None)
        holder = vault.hby.habByPre(admit.sad['ri']) if admit else None
        for aid, item in batch.pending.items():
            if not item.registry:
                continue
            targets[item.registry] = None
            if holder and item.agreement and not item.error:
                offer = vault.hby.db.exns.get((item.offer,))
                if not offer or offer.pre != admit.pre or offer.sad['ri'] != aid:
                    continue
                if grants is not None:
                    grant = grants.get(item.request)
                    if (not grant or grant.pre != admit.pre or grant.sad['ri'] != aid
                            or grant.sad.get('p') != SerderKERI(raw=item.agreement.encode()).said
                            or grant.sad['a'].get('o') != offer.sad['a']['o']):
                        continue
                targets[item.registry] = (holder, admit.pre)
    return targets


def receive_copy_event(vault, message):
    """Verify a private TEL frame only for the registry in an agreed Offer."""
    event = SerderACDC(raw=message)
    if (event.ilk not in ('rip', 'bup') or event.size != len(message)
            or (event.ilk == 'rip') != (event.sn == 0)):
        raise kering.ValidationError('Expected one registry event.')
    regk = event.said if event.ilk == 'rip' else event.sad['rd']
    target = _private_copies(vault).get(regk)
    if not target:
        return
    store = vault.rgy.store
    if store.seqEvent(regk, event.sn):
        return
    if event.ilk == 'rip':
        if event.israid != target[1]:
            raise kering.ValidationError('The registry issuer does not match the Offer.')
        history = b''
    else:
        if not store.seqEvent(regk, event.sn - 1):
            raise kering.MissingChainError('Waiting for the preceding registry event.')
        history = store.cloneTel(regk)
    ingest(vault, regk, history + event.raw)


class RegistrySyncDoer(doing.DoDoer):
    """Publish to a registrar or retrieve from an observer without blocking Qt.

    Exactly one endpoint is required. ``result`` holds the verified state or
    accepted publication summary. ``error`` remains empty on success.
    """

    Timeout = 20.0
    MaxResponse = 8 * 1024 * 1024

    def __init__(self, vault, hab, regk, *, observer_url=None, registrar_url=None, **kwa):
        if bool(observer_url) == bool(registrar_url):
            raise ValueError('Provide either an observer URL or a registrar URL')
        self.vault, self.hab, self.regk = vault, hab, regk
        self.observer_url, self.registrar_url = observer_url, registrar_url
        self.result, self.error, self.manager = None, '', None
        self.querier = None
        super().__init__(doers=[doing.doify(self.sync_do)], **kwa)

    def recur(self, tyme, deeds=None):
        try:
            return super().recur(tyme, deeds)
        except Exception as ex:
            # HIO child exceptions otherwise escape the vault's scheduler. The
            # parent doer's normal exit closes the query, client, and Qt reply.
            self.error = f'Issuer key event retrieval failed: {ex}'
            if signals := getattr(self.vault, 'signals', None):
                signals.emit_doer_event('RegistrySync', 'registry_failed', {
                    'registry': self.regk, 'success': False, 'error': self.error})
            return True

    def _open(self):
        if (getattr(self.vault, 'closed', False) or not self.vault.hby.db.opened
                or not self.vault.rgy.store.opened):
            raise ValueError('The vault is closed')
        if self.vault.hby.habByPre(self.hab.pre) is not self.hab:
            raise ValueError('The query identifier does not belong to this vault')

    def _request(self, url, body, content_type, *, method="POST"):
        self._open()
        target = QUrl(url)
        if target.scheme() not in ('http', 'https') or not target.host():
            raise ValueError('Registry services require an HTTP or HTTPS URL')
        request = QNetworkRequest(target)
        request.setHeader(QNetworkRequest.KnownHeaders.ContentTypeHeader, content_type)
        # A signed request must not be redirected to another endpoint.
        request.setAttribute(QNetworkRequest.Attribute.RedirectPolicyAttribute,
                             QNetworkRequest.RedirectPolicy.ManualRedirectPolicy)
        reply = (self.manager.put(request, body) if method == "PUT"
                 else self.manager.post(request, body))
        reply.setReadBufferSize(self.MaxResponse + 1)
        deadline = monotonic() + self.Timeout
        try:
            while not reply.isFinished():
                self._open()
                if reply.bytesAvailable() > self.MaxResponse:
                    raise ValueError('Registry response exceeds the size limit')
                if monotonic() >= deadline:
                    raise TimeoutError('Registry service request timed out')
                yield self.tock
            self._open()
            status = reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute)
            expected = 204 if method == "PUT" else 200
            if status != expected or reply.error() != QNetworkReply.NetworkError.NoError:
                raise kering.ValidationError(f'Registry service refused the request (HTTP {status})')
            if reply.bytesAvailable() > self.MaxResponse:
                raise ValueError('Registry response exceeds the size limit')
            return bytes(reply.readAll())
        finally:
            if not reply.isFinished():
                reply.abort()
            reply.deleteLater()

    def _kel(self, messages, *, reverse=False):
        chunks = []
        deadline = monotonic() + ScanSeconds
        for msg in messages:
            chunks.append(msg)
            if monotonic() >= deadline:
                yield self.tock
                self._open()
                deadline = monotonic() + ScanSeconds
        return b''.join(reversed(chunks) if reverse else chunks)

    def sync_do(self, tymth, tock=0.0, **opts):
        self.wind(tymth)
        yield self.tock
        try:
            self._open()
            self.manager = QNetworkAccessManager()
            data = {'registry': self.regk, 'success': True}
            if self.registrar_url:
                tel = self.vault.rgy.store.cloneTel(self.regk)
                events = _events(tel)
                if events[0].said != self.regk or events[0].israid != self.hab.pre:
                    raise ValueError('Only the registry issuer can publish this registry')
                regeventing.vet(rip=events[0], updates=events[1:], db=self.vault.hby.db)
                kel = yield from self._kel(self.hab.db.clonePreIter(pre=self.hab.pre, gvrsn=kering.Vrsn_2_0))
                payload = json.dumps({'kel': kel.decode(), 'tel': tel.decode()}).encode()
                raw = yield from self._request(self.registrar_url.rstrip('/') + '/ingest', payload,
                                            'application/json')
                summary = json.loads(raw)
                if (not isinstance(summary, dict)
                        or summary.get('accepted', {}).get(self.regk) != len(events)
                        or self.regk in summary.get('pending', {})
                        or self.regk in summary.get('rejected', {})):
                    raise kering.ValidationError('The registrar has not accepted the complete registry')
                self.result = summary
                event = 'registry_published'
            else:
                base = self.observer_url.rstrip('/')
                # The query uses the latest signing keys. Later interaction events
                # can still be waiting for receipts and do not change those keys.
                signer = self.hab.kever.lastEst.d
                kel = yield from self._kel(reverse_kel(self.hab, signer), reverse=True)
                if self.hab.kever.lastEst.d != signer:
                    raise kering.ValidationError('Signing keys changed while preparing the observer query')
                try:
                    yield from self._request(base + '/', kel, CESR_CONTENT_TYPE, method="PUT")
                except kering.ValidationError as ex:
                    raise kering.ValidationError(
                        f'Observer signer key history could not be submitted. {ex}') from ex
                # The observer can take longer than the query's replay window to verify the KEL.
                if self.hab.kever.lastEst.d != signer:
                    raise kering.ValidationError('Signing keys changed while submitting the observer key history')
                query = eventing.query(pre=self.hab.pre, route='tels', query={'i': self.regk},
                                       stamp=helping.nowIso8601(), version=kering.Vrsn_2_0)
                signed = self.hab.endorse(query, last=True, framed=False, gvrsn=kering.Vrsn_2_0)
                raw = yield from self._request(base + '/', bytes(signed), CESR_CONTENT_TYPE)
                previous = self.vault.rgy.store.head(self.regk)
                try:
                    self.result = ingest(self.vault, self.regk, raw)
                except kering.MissingAnchorError:
                    events = _events(raw)
                    issuer, head = events[0].israid, events[-1]
                    # A TEL body does not authorize endpoints for an unknown issuer.
                    if issuer not in self.vault.hby.kevers:
                        raise
                    seal = dict(i=self.regk, s=head.sad['n'], d=head.said)
                    self.querier = querying.AnchorQuerier(
                        hby=self.vault.hby, hab=self.hab, pre=issuer, anchor=seal,
                        version=kering.Vrsn_2_0, gvrsn=kering.Vrsn_2_0, kind=kering.Kinds.json)
                    self.extend([self.querier])
                    deadline = monotonic() + self.Timeout
                    while not self.querier.done:
                        self._open()
                        if monotonic() >= deadline:
                            raise TimeoutError('Issuer key event retrieval timed out')
                        yield self.tock
                    # The normal mailbox parser and Kevery must accept the replay.
                    self.result = ingest(self.vault, self.regk, raw)
                data['changed'] = self.querier is not None or previous is None or previous.qb64 != self.result.said
                event = 'registry_loaded'
            if signals := getattr(self.vault, 'signals', None):
                signals.emit_doer_event('RegistrySync', event, data)
        except Exception as ex:
            self.error = str(ex)
            if signals := getattr(self.vault, 'signals', None):
                signals.emit_doer_event('RegistrySync', 'registry_failed',
                                       {'registry': self.regk, 'success': False, 'error': self.error})
        finally:
            if self.querier is not None:
                self.remove([self.querier])
                self.querier = None
            if self.manager is not None:
                self.manager.deleteLater()
                self.manager = None
        return True


def required(sad):
    """List registry declarations actually disclosed in this credential."""
    sections = [sad]
    if isinstance(sad.get('a'), dict):
        sections.append(sad['a'])
    aggregate = sad.get('A')
    if isinstance(aggregate, list):
        sections.extend(block for block in aggregate[1:] if isinstance(block, dict))
    return list(dict.fromkeys(section['rd'] for section in sections
                             if isinstance(section.get('rd'), str) and section['rd']))


class RegistryEvidenceDoer(doing.DoDoer):
    """Keep disclosed registry evidence current for one open vault.

    Work is reconstructed from issued credentials, accepted Grants, and native
    proof escrow. Successful freshness and publication checks are never carried
    across a vault reopen. Services are configured in ``hby.cf['registries']``.

    An optional private_fetch(hab, issuer, regk) creates a transport doer.
    Its result is None while pending or (TEL bytes, SIT proofs by event SAID).
    """

    Refresh = 60.0
    Retry = 5.0
    ConcurrentPerService = 2

    def __init__(self, vault, *, private_fetch=None, **kwa):
        self.vault = vault
        self.private_fetch = private_fetch
        config = (vault.hby.cf.get() or {}).get('registries', {})
        self.registrar_url = config.get('registrar')
        self.observer_url = config.get('observer')
        self.errors = {}
        self._issuers = {}
        self._restore_grants = True
        self._requests, self._fetched, self._published = {}, {}, {}
        self._active, self._next_attempt = {}, {}
        super().__init__(doers=[doing.doify(self.sync_do)], **kwa)

    def _configure(self):
        config = (self.vault.hby.cf.get() or {}).get('registries', {})
        endpoints = config.get('registrar'), config.get('observer')
        if endpoints != (self.registrar_url, self.observer_url):
            self.remove(list(self._active.values()))
            self._active.clear()
            self._fetched.clear()
            self._published.clear()
            self._next_attempt.clear()
            self.errors.clear()
            self.registrar_url, self.observer_url = endpoints

    def ensure(self, regk, hab):
        """Queue a registry check and return whether its observer evidence is fresh."""
        self._configure()
        if self.vault.hby.habByPre(hab.pre) is not hab:
            raise ValueError('The query identifier does not belong to this vault')
        self._requests[regk] = hab
        if not self.observer_url:
            self.errors[regk] = 'Open Settings and configure an observer URL to verify current registry status'
            return False
        return self._fresh(regk, monotonic())

    def _fresh(self, regk, now):
        fetched = self._fetched.get(regk)
        if fetched is None or now - fetched[1] >= self.Refresh:
            return False
        head = self.vault.rgy.store.head(regk)
        return bool(head and fetched[0] == head.qb64)

    def published(self, regk):
        """Return whether the registrar accepted the current local registry head."""
        self._configure()
        head = self.vault.rgy.store.head(regk)
        return bool(head and self._published.get(regk) == head.qb64)

    def _publications(self):
        for regk, issuer in self._issuers.items():
            # Only directly sealed TELs belong on the controller publication endpoint.
            if (hab := self.vault.hby.habByPre(issuer)) is not None and self.vault.rgy.store.anchor(regk):
                head = self.vault.rgy.store.head(regk)
                if head and self._published.get(regk) != head.qb64:
                    yield regk, hab, head.qb64

    def _dispatch(self, operation, candidates, now):
        slots = self.ConcurrentPerService - sum(op == operation for op, _ in self._active)
        if slots <= 0:
            return
        # Serve the oldest due request, even when new registries keep arriving.
        due = []
        for regk, hab, detail in candidates:
            key = (operation, regk)
            eligible = self._next_attempt.setdefault(key, now)
            if key not in self._active and eligible <= now:
                due.append((eligible, regk, hab, detail))
        for _, regk, hab, detail in nsmallest(slots, due, key=lambda item: item[0]):
            if operation == 'fetch':
                worker = RegistrySyncDoer(self.vault, hab, regk, observer_url=self.observer_url)
            elif operation == 'private':
                try:
                    worker = self.private_fetch(hab, detail, regk)
                except (OSError, ValueError, kering.KeriError) as ex:
                    self.errors[regk] = str(ex)
                    self._next_attempt[operation, regk] = now + self.Retry
                    continue
            else:
                worker = RegistrySyncDoer(self.vault, hab, regk, registrar_url=self.registrar_url)
                worker.published_head = detail
            self._active[operation, regk] = worker
            self.extend([worker])

    def _poll_targets(self):
        grants = {}
        if self.private_fetch:
            # Native proof context excludes partially signed messages in the same escrow.
            now = helping.nowUTC()
            for said, pending in self.vault.auxiliary.grants.items():
                if now <= pending.deadline and self.vault.hby.db.epse.get((said,)):
                    grants[pending.grant.sad.get('x')] = pending.grant
        return _private_copies(self.vault, grants=grants)

    def _discover(self, proofs):
        from keri.peer import exchanging

        default = next(iter(self.vault.hby.habs.values()))
        deadline = monotonic() + ScanSeconds
        if self.observer_url:
            # Each accepted copy must query with its own identifier, including after restart.
            for _, batch in self.vault.db.bulk.getTopItemIter():
                for aid, regk in batch.registries.items():
                    self._requests[regk] = self.vault.hby.habByPre(aid)
                if monotonic() >= deadline:
                    yield self.tock
                    deadline = monotonic() + ScanSeconds
        for (regk,), _ in self.vault.rgy.baser.heads.getTopItemIter():
            if regk not in self._issuers:
                # The registry SAID fixes the issuer. Ownership can change when a vault gains a habitat.
                if rip := self.vault.rgy.store.seqEvent(regk, 0):
                    self._issuers[regk] = rip.israid
            # A published tree may contain other holders' registries or precede the
            # signed Offer. Only a known exchange can select a signer for a child.
            if self.observer_url and self.vault.rgy.store.anchor(regk):
                owner = self.vault.hby.habByPre(self._issuers.get(regk, ''))
                self._requests.setdefault(regk, owner or default)
            if monotonic() >= deadline:
                yield self.tock
                deadline = monotonic() + ScanSeconds
        if not self.observer_url:
            return
        proofs.update(said for (said,), _ in self.vault.hby.db.epse.getTopItemIter())
        grants = iter(proofs)
        if self._restore_grants:
            # Rebuild older wallets once. New admissions already call ensure for each registry.
            grants = chain(grants, (record.grant for _, record in self.vault.db.accepted.getTopItemIter()))
        for said in grants:
            if monotonic() >= deadline:
                yield self.tock
                deadline = monotonic() + ScanSeconds
            exn = (self.vault.hby.db.epse.get((said,))
                   or self.vault.hby.db.exns.get((said,)))
            if exn is None:
                continue
            hab = self.vault.hby.habByPre(exn.sad.get('ri', '')) or default
            for nest in exchanging.loadParsedNestedSubstreams(self.vault.hby, said):
                # A direct copy cannot nominate a public lookup, even for an unexpected child.
                if (exn.route == '/ipex/grant' and sedi.is_copy(nest.serder.sad)
                        and nest.serder.iseaid == exn.sad['ri']):
                    continue
                for regk in required(nest.serder.sad):
                    self._requests.setdefault(regk, hab)
        self._restore_grants = False

    def sync_do(self, tymth, tock=0.0, **opts):
        self.wind(tymth)
        yield self.tock
        next_discovery = 0.0
        try:
            while not getattr(self.vault, 'closed', False) and self.vault.hby.db.opened:
                self._configure()
                now = monotonic()
                for key, worker in list(self._active.items()):
                    if not worker.done:
                        continue
                    operation, regk = key
                    del self._active[key]
                    self.remove([worker])
                    if operation == 'private':
                        target = self._poll_targets().get(regk)
                        if not target:
                            continue
                        if not worker.error and worker.result is None:
                            self.errors.pop(regk, None)
                            self._next_attempt[key] = now + self.Refresh
                            continue
                        if not worker.error:
                            try:
                                stream, proofs = worker.result
                                ingest(self.vault, regk, stream, sit_proofs=proofs, copy_issuer=target[1])
                            except Exception as ex:
                                worker.error = str(ex)
                    if worker.error:
                        self.errors[regk] = worker.error
                        self._next_attempt[key] = now + self.Retry
                    else:
                        self.errors.pop(regk, None)
                        self._next_attempt[key] = now
                        if operation == 'fetch':
                            self._fetched[regk] = (worker.result.said, now)
                        elif operation == 'private':
                            self._next_attempt[key] = now + self.Refresh
                        else:
                            self._published[regk] = worker.published_head
                    if signals := getattr(self.vault, 'signals', None):
                        signals.emit_doer_event('RegistryEvidence', 'status_checked', {
                            'registry': regk, 'operation': operation,
                            'success': not bool(worker.error), 'error': worker.error})
                proofs = set()
                cues = self.vault.exc.cues
                for _ in range(len(cues)):
                    cue = cues.popleft()
                    if cue.get('kin') == 'proof':
                        if cue.get('said'):
                            proofs.add(cue['said'])
                    elif cue.get('kin') != 'saved':
                        cues.append(cue)
                # Saved messages already notify the UI through IpexHandler.handle.
                # Proof escrows persist, so retrieval can resume after configuration.
                if ((self.registrar_url or self.observer_url) and self.vault.hby.habs
                        and (proofs or self.tyme >= next_discovery)):
                    yield from self._discover(proofs)
                    next_discovery = self.tyme + 1.0
                    self._configure()  # Settings may change while discovery yields.
                if self.observer_url or self.private_fetch:
                    private = self._poll_targets()
                if self.private_fetch:
                    self._dispatch('private', ((regk, *target) for regk, target in private.items() if target), now)
                if self.observer_url:
                    fetches = ((regk, hab, None) for regk, hab in self._requests.items()
                               if hab and regk not in private and not self._fresh(regk, now))
                    self._dispatch('fetch', fetches, now)
                if self.registrar_url:
                    self._dispatch('publish', self._publications(), now)
                yield 0.125 if self._active else 1.0
        finally:
            self.remove(list(self._active.values()))
            self._active.clear()


class CreateRegistryDoer(CredentialUpdateDoer):
    """Register one retained inception after its anchor reaches witness quorum."""

    def __init__(self, vault, hab, name, codes=None, **kwa):
        self.vault, self.hab, self.name = vault, hab, name
        self.operation = uuid.uuid4().hex
        self.estate = hab.kever.lastEst.d
        self.codes = list(codes or [])
        self.registry, self.error = None, ''
        self.stage = 'creating'
        super().__init__(doers=[doing.doify(self.createDo)], **kwa)

    def recur(self, tyme, deeds=None):
        try:
            return super().recur(tyme, deeds)
        except Exception as ex:
            self.error = str(ex)
            self.vault.signals.emit_doer_event('CreateRegistry', 'failed',
                                               {'error': self.error, 'operation': self.operation})
            return True

    def createDo(self, tymth=None, tock=0.0, **kwa):
        self.wind(tymth)
        yield self.tock
        receiptor = None
        try:
            if (getattr(self.vault, 'closed', False) or
                    self.vault.hby.habByPre(self.hab.pre) is not self.hab):
                raise ValueError('The vault is closed or this identifier does not belong to it')
            if self.hab.kever.lastEst.d != self.estate:
                raise ValueError('Identifier key state changed. Review witness authentication again.')
            if isinstance(self.hab, GroupHab) or not self.name.strip():
                raise ValueError('Choose an individual local controller and a registry name')
            rip = self.vault.db.registry_creations.get((self.name,))
            registry = self.vault.rgy.registryByName(self.name)
            if registry is not None and (rip is None or registry.regk != rip.said):
                raise ValueError('Choose an unused registry name')
            if rip is None:
                if not self.hab.db.fullyWitnessed(self.hab.kever.serder):
                    raise ValueError('Finish witness authentication for this identifier before creating another registry')
                rip = messaging.regcept(israid=self.hab.pre)
                self.vault.db.registry_creations.put((self.name,), rip)
            if rip.israid != self.hab.pre:
                raise ValueError('Resume this registry with its original controller')
            auths = {}
            for entry in self.codes:
                wit, code = entry.split(':', 1)
                auths[wit] = f'{code}#{helping.nowIso8601()}'
            self.codes.clear()
            try:
                sn, _ = regeventing.vetAnchor(rip, db=self.hab.db, issuer=self.hab.pre)
                anchor = SerderKERI(raw=self.hab.msgOwnEvent(sn=sn))
            except kering.MissingAnchorError:
                if not self.hab.db.fullyWitnessed(self.hab.kever.serder):
                    raise ValueError('Finish witness authentication for this identifier before creating another registry')
                seal = dict(i=rip.said, s=rip.sad['n'], d=rip.said)
                raw = self.hab.rotate(data=[seal]) if self.hab.kever.estOnly else self.hab.interact(data=[seal])
                anchor = SerderKERI(raw=raw)
            estate = self.hab.kever.lastEst.d
            threshold = self.hab.kvy.fetchEstEvent(self.hab.pre, anchor.sn).bner.num
            witnesses = [wit.qb64 for wit in self.hab.kvy.fetchWitnessState(self.hab.pre, anchor.sn)]
            if threshold != self.hab.kever.toader.num or witnesses != self.hab.kever.wits:
                raise ValueError('The registry anchor needs its original witness configuration')
            if not self.hab.db.fullyWitnessed(anchor):
                self.stage = 'witnessing'
                receiptor = LocksmithReceiptor(hby=self.vault.hby)
                self.extend([receiptor])
                yield from self.receipt(self.hab, anchor, receiptor, auths)
            if (getattr(self.vault, 'closed', False) or self.hab.kever.lastEst.d != estate):
                raise ValueError('Identifier key state changed. Review witness authentication again.')
            if not self.hab.db.fullyWitnessed(anchor):
                raise kering.MissingWitnessSignatureError('Registry anchor still needs witness authentication')
            # No managed registry or alias exists until its sealing event has quorum.
            self.registry = self.vault.rgy.registryByName(self.name)
            if self.registry is None:
                self.registry = Registrar(rgy=self.vault.rgy).makeRegistry(
                    name=self.name, prefix=self.hab.pre, uuid=rip.sad['u'], stamp=rip.sad['dt'])
            if self.registry.regk != rip.said or not self.registry.anchorMsg(rip.said):
                raise kering.ValidationError('Registry anchor is still pending')
            self.stage = 'publishing'
            yield from self.publish([self.registry])
            self.vault.db.registry_creations.rem((self.name,))
            self.vault.signals.emit_doer_event('CreateRegistry', 'created', {'registry': self.registry.regk, 'operation': self.operation})
        except (OSError, kering.KeriError, ValueError) as ex:
            self.error = str(ex)
            if self.vault.db.opened:
                self.vault.signals.emit_doer_event('CreateRegistry', 'failed', {'error': self.error, 'operation': self.operation})
        finally:
            if receiptor is not None:
                self.remove([receiptor])
