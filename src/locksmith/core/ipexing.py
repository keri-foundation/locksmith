# -*- encoding: utf-8 -*-
"""Native exchanges with V2 JSON bodies and V2 CESR attachments."""
from collections import deque
from collections.abc import Mapping
from contextlib import closing
from datetime import timedelta
from itertools import islice
from time import monotonic
import random
import uuid

from hio.base import doing
from hio.core.http import httping
from keri import help, kering
from keri.acdc import Registrar, auxing, evaluating, ipexing, regeventing
from keri.app import agenting, forwarding
from keri.app.habbing import GroupHab
from keri.core import Aggor, Blinder, BlindState, Compactor, Saider, SealEvent, SerderACDC, SerderKERI, parsing
from keri.help import helping
from keri.peer import exchanging

from locksmith.core import credentialing, sedi
from locksmith.core.messaging import delivery_route, receiving_ready
from locksmith.core.receipting import LocksmithReceiptor
from locksmith.db.basing import (AcceptedCredential, CopyAuthorization, CredentialRequest, GrantReceipt,
                                   IpexSubmission, IssuedCredential, PresentationProof)

logger = help.ogler.getLogger(__name__)


def load_handlers(vault):
    """Keep wallet policy on the six IPEX routes and use native auxiliary rounds."""
    auxiliary = sedi.AuxiliaryHandler(vault)
    auxiliary.registerRoutes(vault.hby.kvy, vault.hby.rvy.rtr)
    auxiliary.exc = vault.exc
    auxiliary.grantProofTimeout = vault.exc.delta
    for verb in ('apply', 'offer', 'agree', 'grant', 'admit', 'spurn'):
        handler = IpexHandler(f'/ipex/{verb}', vault)
        if verb == 'grant':
            handler.auxiliary = auxiliary
        vault.exc.addHandler(handler)
    return auxiliary


def _managed_copy(wallet, message):
    if message.route in ('/ipex/offer', '/ipex/grant') and message.sad.get('x'):
        for _, batch in wallet.bulk.getTopItemIter():
            item = batch.pending.get(message.sad['ri'])
            if batch.active and item and item.request == message.sad['x']:
                return item
    return None


class IpexHandler(ipexing.IpexHandler):
    """Apply the wallet's endpoint and incoming-notification policy."""

    def __init__(self, route, vault):
        super().__init__(route, vault.hby, vault.notifier, vault.rgy)
        self.wallet = vault.db
        self.signals = vault.signals

    def verify(self, serder, attachments=None, nests=None, sscs=None, evidence=None):
        if serder.pvrsn.major != 2 or not ({serder.pre, serder.ked.get('ri')} & self.hby.prefixes):
            return False
        for nest in nests or []:
            credential = nest.get('serder') if isinstance(nest, dict) else nest.serder
            issuer = getattr(credential, 'israid', None)
            if issuer:
                try:
                    # Native current-key checks use get(), which does not load disk state.
                    self.hby.db.kevers[issuer]
                except KeyError:
                    pass
            schema = credential.sad.get('s')
            if (serder.route in ('/ipex/offer', '/ipex/grant')
                    and serder.sad.get('ri') in self.hby.prefixes and isinstance(schema, str)
                    and self.hby.db.schema.get((schema,)) is None
                    and (schemer := credentialing.builtin_schemas().get(schema)) is not None):
                self.hby.db.schema.put((schema,), schemer)
        try:
            return super().verify(serder, attachments=attachments, nests=nests,
                                  sscs=sscs, evidence=evidence)
        except ipexing.MissingIssuerRegistryProofError:
            # A bulk anchor can arrive long after the transport's proof timeout.
            if deadline := self._copy_deadline(serder):
                pending = self.auxiliary.grants[serder.said]
                self.auxiliary.grants[serder.said] = pending._replace(deadline=deadline)
            raise
        except kering.MissingSchemaError as ex:
            if serder.route in ('/ipex/offer', '/ipex/grant') and serder.sad.get('ri') in self.hby.prefixes:
                said = ex.args[0]
                if (schemer := credentialing.builtin_schemas().get(said)) is not None:
                    self.hby.db.schema.put((said,), schemer)
            # Keripy retains the exchange and retries all checks through its normal escrow.
            raise

    def _copy_deadline(self, grant):
        if grant and grant.route == '/ipex/grant' and (item := _managed_copy(self.wallet, grant)):
            if item.agreement and SerderKERI(raw=item.agreement.encode()).said == grant.sad.get('p'):
                request = self.hby.db.exns.get((item.request,))
                policy = self.hby.db.kramCTYP.get('~')
                if request and policy:
                    return helping.fromIso8601(request.stamp) + timedelta(milliseconds=policy.xl)
        return None

    def proofEscrowExpired(self, said, *, now):
        # The native pending context is in memory. Rebuild its bound on reopen.
        if self.auxiliary and said not in self.auxiliary.grants:
            if deadline := self._copy_deadline(self.hby.db.epse.get((said,))):
                return now > deadline
        return super().proofEscrowExpired(said, now=now)

    def handle(self, serder, attachments=None, nests=None, sscs=None):
        if self.auxiliary is not None:
            # retryGrant discards supplemental proofs when this call returns.
            for proof in self.auxiliary.issuerBlinders(serder, store=self.rgy.store):
                self.wallet.openings.put((serder.said, proof.said), proof.data)
        if serder.pre not in self.hby.prefixes and not _managed_copy(self.wallet, serder):
            if serder.route == '/ipex/apply':
                self._queue_copy(serder)
            elif serder.route == '/ipex/admit':
                grant = self.hby.db.exns.get((serder.sad['p'],))
                for said in grant.sad['a'].get('o', []):
                    if (batch := self.wallet.bulk.get((said,))) and not batch.admit:
                        batch.admit = serder.said
                        self.wallet.bulk.pin((said,), batch)
                        self.signals.emit_doer_event('Ipex', 'bulk_authorized', {'said': said})
            super().handle(serder, attachments=attachments, nests=nests, sscs=sscs)
        elif self.auxiliary is not None:
            self.auxiliary.grants.pop(serder.said, None)
        elif serder.route in ('/ipex/admit', '/ipex/spurn'):
            prior = self.hby.db.exns.get((serder.ked['p'],))
            if prior is not None and prior.route == '/ipex/grant':
                auxing.clearAuxiliary(self.hby, prior)
        self.signals.emit_doer_event('Ipex', 'saved', {'said': serder.said})

    def _queue_copy(self, request):
        """Reserve a signed Apply only when it matches the issuer's prior consent."""
        key = request.sad['ri'], request.pre
        copy = self.wallet.copy_authorizations.get(key)
        if not copy or copy.request or copy.offer:
            return
        accepted = self.wallet.accepted.get((copy.authorization,))
        receipt = accepted and self.wallet.receipts.get((key[0], accepted.grant))
        if not receipt or receipt.status != 'accepted' or not receipt.issue_copies:
            return
        nodes = {n.serder.said: n.serder.sad for n in exchanging.loadParsedNestedSubstreams(self.hby, accepted.grant)}
        attrs = nodes.pop(copy.authorization)['a']
        position = copy.index - int(attrs['index'], 16)
        expected = {'m': request.sad['a'].get('m'), 'ax': [True]}
        if 'prds' in attrs:
            expected['preg'] = attrs['prds'][position]
        plan = _issuance_plan(_disclosure_plan(copy.primary, nodes))
        if (attrs['aids'][position] == request.pre and request.sad['a'] == expected
                and request.sad['q'] == {'dp': plan}):
            copy.request = request.said
            self.wallet.copy_authorizations.pin(key, copy)


class MissingRouteError(kering.ConfigurationError):
    """The recipient needs an introduction with a usable delivery endpoint."""


def _edge_nodes(sad):
    """Yield far node SAIDs and paths, including nested edge groups."""
    edges = sad.get('e')
    blocks = [(edges, 'e/')] if isinstance(edges, Mapping) else (
        [(edge, f'e/{index}/') for index, edge in enumerate(edges)] if isinstance(edges, list) else [])
    for edge, path in blocks:
        groups = deque([(edge, path, False)])
        while groups:
            group, path, nested = groups.popleft()
            if not isinstance(group, Mapping):
                raise kering.ValidationError('Invalid retained credential edges')
            if 'n' in group:
                yield group['n'], path + '_/'
                continue
            labels = evaluating.EdgeGroupLabels if nested else evaluating.EdgeSectionLabels
            groups.extend((node, path + label + '/', True)
                          for label, node in group.items() if label not in labels)


def _require_route(vault, hab, recipient, reply=True):
    """Return the delivery route and check that the sender can receive a required reply."""
    route = delivery_route(hab, recipient)
    if route is None:
        raise MissingRouteError('No explicit delivery route is available. Import an introduction with an HTTP or HTTPS mailbox, agent, or controller address.')
    if reply and not receiving_ready(vault, hab):
        raise kering.ConfigurationError('This identifier cannot receive replies. Open Connection details to check its HTTP or HTTPS address.')
    return route


def _require_vault(vault, hab=None):
    if getattr(vault, 'closed', False) or not vault.db.opened or not vault.hby.db.opened:
        raise ValueError('The vault is closed')
    if hab is not None and hab is not vault.hby.habByPre(hab.pre):
        raise ValueError('The identifier does not belong to this vault')


def _check_recipient(origin, sender, recipient):
    if sedi.schema_id(origin) == sedi.BULK_AUTH:
        if not issuer_delivery(sender, recipient, origin):
            raise kering.ValidationError('Only send a bulk authorization to its named issuing agent.')
        sedi.check_authorization(origin)
    elif sedi.is_copy(origin.sad) and sender == origin.israid:
        raise kering.ValidationError('Use the authorized issuer exchange for this copy.')


def _validate_outgoing_grant(vault, hab, grant):
    """Recheck retained proofs before a new or retried disclosure leaves the wallet."""
    for (_, regk), proof in vault.db.presentations.getTopItemIter(keys=(grant.said,)):
        # This wallet attached the opening for its binding update only.
        head = vault.rgy.store.head(regk)
        if head is None or head.qb64 != proof.update:
            raise kering.ValidationError('The presentation registry binding changed. Start a new presentation.')
    for nest in exchanging.loadParsedNestedSubstreams(vault.hby, grant.said):
        if nest.serder.said == grant.sad['a']['o'][0]:
            if sedi.is_copy(nest.serder.sad) and nest.serder.israid == hab.pre:
                _verify_copy_state(vault, grant, nest.serder)
                assignment = vault.db.copy_authorizations.get((hab.pre, grant.sad['ri']))
                _active_authorization(vault, assignment.authorization, hab)
                continue
            _check_recipient(nest.serder, hab.pre, grant.sad['ri'])
        credentialing.require_registry_evidence(vault, nest.serder, hab)
        state = credentialing.authentication(vault, nest)
        if state['et'] not in ('issued', 'authenticated'):
            raise kering.ValidationError(f"Credential state is {state['et']}, not issued")


def prepare(vault, hab, serder, attachment):
    """Retain a new local message, or reuse its previously verified copy.

    This is submission preparation, not intake of additional attachments.
    """
    _require_vault(vault, hab)
    if hab is not vault.hby.habByPre(serder.pre) or serder.pvrsn.major != 2:
        raise ValueError('IPEX must be signed by this vault')
    if not serder.route.startswith('/ipex/'):
        raise ValueError('Expected an IPEX message')
    if not vault.exc.complete(serder.said):
        if error := exchange_error(vault, serder, sending=True):
            raise kering.ValidationError(error)
        vault.mbx.parser.parse(ims=bytearray(serder.raw + attachment), local=True,
                               version=kering.Vrsn_2_0)
    if not vault.exc.complete(serder.said):
        raise kering.ValidationError('Outgoing IPEX has not passed protocol verification')
    if serder.route == '/ipex/grant' and serder.sad['a'].get('o'):
        _validate_outgoing_grant(vault, hab, serder)
    return exchanging.serializeMessage(vault.hby, serder.said)


def _presentation_requirements(sender, recipient, origin, nodes):
    """Resolve declarations for the sender and origin principal of a wallet Grant."""
    nodes = list(nodes)
    root = next((node for node in nodes if node.said == origin), None)
    if root is None:
        raise ValueError('Grant origin evidence is missing')
    grantors = {sender, root.iseaid or root.israid}
    issuance = (sender, recipient) == (root.israid, root.iseaid)
    for acdc in nodes:
        declarations = ipexing.IpexHandler._presentationRegistries(acdc)
        if declarations is None:
            raise ValueError('The presentation registry declaration is hidden or malformed')
        for controller, regk in declarations:
            if controller in grantors and not (issuance and controller == recipient):
                yield controller, regk


def presentation_registries(vault, sender, recipient, origin, nodes):
    """Resolve required holder registries without changing native declarations."""
    registries = {}
    for controller, regk in _presentation_requirements(sender, recipient, origin, nodes):
        registry = vault.rgy.regs.get(regk)
        if registry is None or registry.hab.pre != controller:
            raise ValueError('This disclosure requires a presentation registry controlled by another vault')
        if isinstance(registry.hab, GroupHab):
            raise ValueError('Presentation preparation requires an individual local controller')
        registries[regk] = registry
    return registries


class PresentationBusy(ValueError):
    """Another live Grant still needs the same presentation binding."""


def _check_presentation_reuse(vault, serder, registries):
    """Keep a Grant verifiable until its recipient replies or its exchange expires."""
    # Interrupted copy Grants own their saved bindings even before parsing completes.
    for _, assigned in vault.db.copy_authorizations.getTopItemIter():
        if not assigned.grant:
            continue
        pending = SerderKERI(raw=assigned.grant.encode())
        if (pending.said != serder.said and not expiry_error(vault, pending)
                and any(vault.db.presentations.get((pending.said, regk)) for regk in registries)):
            raise PresentationBusy('Resume the earlier issuance in Activity to release this registry.')
    heads = {head.qb64 for regk in registries if (head := vault.rgy.store.head(regk))}
    handler = vault.exc.routes['/ipex/grant']
    for (previous, _), proof in vault.db.presentations.getTopItemIter():
        if proof.update not in heads:
            continue
        # A failed preparation can leave a TEL proof without a sendable Grant.
        grant = vault.hby.db.exns.get((previous,))
        if grant is None:
            continue
        if expiry_error(vault, grant):
            # A Grant signed near exchange expiry can still arrive within KRAM's delivery lag.
            policy = vault.hby.db.kramCTYP.get('~')
            age = (helping.nowUTC() - helping.fromIso8601(grant.stamp)).total_seconds() * 1000
            if age > policy.ll + policy.d:
                continue
        reply = handler.response(grant)
        if reply is None or reply.route not in ('/ipex/admit', '/ipex/spurn'):
            raise PresentationBusy(f'Presentation registry is waiting for a reply to Grant {previous}. '
                                   'Check its delivery in Credentials → Activity.')


def submit(vault, hab, serder, attachment, *, codes=None):
    """Retain a signed message and authorize its delivery by the vault worker."""
    _queue(vault, hab, serder, attachment, codes=codes)
    return serder.said


def _queue(vault, hab, serder, attachment, *, codes):
    """Return the presentation worker if a registry binding must finish first."""
    _require_vault(vault, hab)
    if serder.pre != hab.pre or serder.pvrsn.major != 2:
        raise ValueError('IPEX must be signed by this vault')
    if error := _legacy_opener_error(vault, serder, sending=True):
        raise kering.ValidationError(error)
    if serder.route == '/ipex/grant' and serder.sad['a'].get('o') and not vault.exc.complete(serder.said):
        if error := expiry_error(vault, serder):
            raise kering.ValidationError(error)
        parsed, = parsing.Parser().parse(ims=bytearray(serder.raw + attachment),
                                          processive=False, version=kering.Vrsn_2_0)
        registries = presentation_registries(vault, serder.pre, serder.sad['ri'],
                                             serder.sad['a']['o'][0],
                                             [nest.serder for nest in parsed.nests])
        if registries:
            for doer in vault.doers:
                if not isinstance(doer, PresentIpexDoer) or doer.done:
                    continue
                if doer.serder.said == serder.said:
                    return doer
                if registries.keys() & doer.registries.keys():
                    raise PresentationBusy('Another presentation is being prepared with this registry')
            _check_presentation_reuse(vault, serder, registries)
            doer = PresentIpexDoer(vault, hab, parsed, registries, codes=codes)
            vault.extend([doer])
            return doer
    prepare(vault, hab, serder, attachment)
    if vault.db.outbox.put((serder.said,), IpexSubmission()):
        vault.signals.emit_doer_event('Ipex', 'queued', {'said': serder.said})


def retry(vault, said):
    """Retry an existing submission without building or signing another message."""
    _require_vault(vault)
    record = vault.db.outbox.get((said,))
    if record is None:
        raise ValueError('No saved submission to retry')
    if error := exchange_error(vault, vault.hby.db.exns.get((said,)), sending=True):
        raise kering.ValidationError(error)
    if record.status != 'sending':
        record.status, record.error, record.retry_at = 'pending', '', 0.0
        record.attempts = 0
        record.missing_route = False
        vault.db.outbox.pin((said,), record)
        vault.signals.emit_doer_event('Ipex', 'queued', {'said': said})


def grant_evidence(vault, grant_said):
    """Load the origin and disclosed nodes from the same verified Grant."""
    grant, origin, nodes = credentialing.grant_nodes(vault, grant_said)
    credentialing.add_openings(vault, grant, nodes)
    return origin.serder, nodes


def grant_credential(vault, grant_said):
    return grant_evidence(vault, grant_said)[0]


def _disclosure_plan(origin, nodes):
    """Name the retained nodes in native BFS order without expanding their fields."""
    plan, seen = [], set()
    pending = deque([(origin, '/')])
    while pending:
        said, prefix = pending.popleft()
        if said in seen:
            continue
        if said not in nodes:
            raise kering.ValidationError('Linked credential evidence is missing')
        seen.add(said)
        sad = nodes[said]
        schema = sad['s']
        plan.append([schema if isinstance(schema, str) else schema['$id'], prefix, []])
        pending.extend((far, prefix + path) for far, path in _edge_nodes(sad))
    if seen != nodes.keys():
        raise kering.ValidationError('Retained evidence contains unrelated credentials')
    return [plan]


def issuer_delivery(sender, recipient, credential):
    """Return whether an exchange delivers a credential from its issuer to its issuee."""
    return (sender, recipient) == (credential.israid, credential.iseaid)


def _credential_evidence(vault, credential_said, hab=None):
    """Load the retained origin and its linked credentials."""
    view = credentialing.credential(vault, credential_said)
    if view['status']['et'] not in ('issued', 'authenticated'):
        raise kering.ValidationError('Credential does not have a verified issued state or issuer authentication')
    if hab is not None:
        if sedi.is_copy(view['sad']) and view['held'] and hab.pre != view['subject']:
            raise kering.ValidationError('Use the identifier that holds this copy.')
        credentialing.require_registry_evidence(vault, SerderACDC(sad=view['sad']), hab)
    artifacts = dict(view['artifacts'])
    # Received credentials already retain the native Grant's complete evidence.
    pending = [view] if vault.db.issued.get((credential_said,)) else []
    while pending:
        current = pending.pop()
        for said, _ in _edge_nodes(current['sad']):
            if said == credential_said or said in artifacts:
                continue
            source = credentialing.credential(vault, said)
            if hab is not None:
                credentialing.require_registry_evidence(vault, SerderACDC(sad=source['sad']), hab)
            if source['status']['et'] not in ('issued', 'authenticated'):
                raise kering.ValidationError(f'Source credential {said} is not issued')
            artifacts[said] = source['proof']
            artifacts.update(source['artifacts'])
            if vault.db.issued.get((said,)):
                pending.append(source)
    nodes = {credential_said: view['sad']}
    for stream in artifacts.values():
        ims = bytearray(stream)
        parsed = parsing.Parser().parse(ims=ims, processive=False, version=kering.Vrsn_2_0)
        if len(parsed) != 1 or ims or not isinstance(parsed[0].serder, SerderACDC):
            raise kering.ValidationError('Invalid retained credential evidence')
        if sedi.schema_id(parsed[0].serder) == sedi.BULK_AUTH:
            raise kering.ValidationError('A bulk authorization cannot be shared as linked evidence.')
        if hab is not None:
            credentialing.require_registry_evidence(vault, parsed[0].serder, hab)
        state = credentialing.authentication(vault, parsed[0])
        if state['et'] not in ('issued', 'authenticated'):
            raise kering.ValidationError('Source credential does not have a verified issued state')
        nodes[parsed[0].serder.said] = parsed[0].serder.sad
    return view, list(artifacts.values()), _disclosure_plan(credential_said, nodes), nodes


def _offer_disclosure(sender, recipient, credential_said, plan, nodes):
    """Expand an issuance Offer without carrying the Grant's proof attachments."""
    origin = SerderACDC(sad=nodes[credential_said])
    _check_recipient(origin, sender, recipient)
    if not issuer_delivery(sender, recipient, origin):
        return origin, None, plan
    return _issuance_disclosure(credential_said, plan, nodes)


def _issuance_plan(plan):
    return [[[schema, prefix, ['']] for schema, prefix, _ in plan[0]]]


def _issuance_disclosure(credential_said, plan, nodes):
    bodies = [SerderACDC(sad=disclosure_node(nodes, credential_said, prefix))
              for _, prefix, _ in plan[0]]
    return bodies[0], bodies[1:], _issuance_plan(plan)


def grant(vault, hab, credential_said, recipient, message=''):
    """Build a grant from the wallet's retained issuance or received evidence."""
    _require_vault(vault, hab)
    if (batch := vault.db.bulk.get((credential_said,))) and (batch.admit or batch.stopped):
        raise kering.ValidationError('This bulk authorization is already closed.')
    view, artifacts, plan, nodes = _credential_evidence(vault, credential_said, hab)
    disclosed = [SerderACDC(sad=sad) for sad in nodes.values()]
    _check_recipient(disclosed[0], hab.pre, recipient)
    registries = list(_presentation_requirements(hab.pre, recipient, credential_said, disclosed))
    return ipexing.grant(hab, recipient, message, origin=view['proof'], artifacts=artifacts,
                         modifiers={'dp': plan}, kind=kering.Kinds.json,
                         anchorers=[] if registries else None)


def _disclose(nest, paths):
    """Use native constructors and retain the credential's proof attachments."""
    original = nest.serder
    sad = original.sad
    disclosed = dict(sad)
    if paths not in ([], ['']):
        for root in ('a', 'e', 'r'):
            if not isinstance(sad.get(root), Mapping):
                continue
            selected = [path for path in paths if path.startswith(root + '/')]
            if selected:
                compactor = Compactor(mad=sad[root], makify=True, kind=original.kind)
                compactor.compact(paths=selected, root=root)
                disclosed[root] = compactor.partials[tuple(selected)].mad
                if sad[root].get('d') == '':
                    disclosed[root]['d'] = ''
            elif root == 'a':
                compactor = Compactor(mad=sad[root], makify=True, kind=original.kind)
                compactor.compact()
                disclosed[root] = compactor.said
        if isinstance(sad.get('A'), list) and 'A/' not in paths:
            indices = [int(path.strip('/').split('/')[1]) for path in paths if path.startswith('A/')]
            disclosed['A'], _ = Aggor(ael=sad['A'], kind=original.kind).disclose(indices=indices)
        disclosed = SerderACDC(sad=disclosed, makify=True)
        if disclosed.said != original.said:
            raise kering.ValidationError('Disclosure changed the credential commitment')
    else:
        disclosed = original
    return exchanging.serializeParsedSubstream(dict(nest.__dict__, serder=disclosed)), disclosed.sad


def disclosure_node(nodes, origin, prefix):
    """Resolve a plan's virtual edge path against retained credential nodes."""
    node = nodes[origin]
    for part in prefix.strip('/').split('/') if prefix != '/' else []:
        node = nodes[node['n']] if part == '_' else node[int(part)] if isinstance(node, list) else node[part]
    return node


def disclosure(vault, credential_said, *, plan, hab=None):
    """Build selected evidence from a native plan without changing the originals.

    Native IPEX validates the plan and authentication before submission.
    """
    view, artifacts, _, nodes = _credential_evidence(vault, credential_said, hab)
    return _disclose_evidence(view, artifacts, nodes, plan)


def _disclose_evidence(view, artifacts, nodes, plan):
    credential_said = view['sad']['d']
    selected_nodes, streams, parsed = {}, {}, {}
    for stream in [view['proof'], *artifacts]:
        nest, = parsing.Parser().parse(ims=bytearray(stream), processive=False, version=kering.Vrsn_2_0)
        parsed[nest.serder.said] = nest
    for _, prefix, paths in plan[0]:
        node = disclosure_node(nodes, credential_said, prefix)
        streams[node['d']], selected_nodes[node['d']] = _disclose(parsed[node['d']], paths)
    return streams[credential_said], [stream for said, stream in streams.items() if said != credential_said], plan, selected_nodes


def request_schema(exn):
    """Read the origin schema for the composer's retained-node disclosure plans."""
    plan = exn.sad['q'].get('dp', [])
    if len(plan) == 1 and plan[0]:
        schema, path, fields = plan[0][0]
        if path == '/':
            return schema
    return None


def requests_presentation_registry(schema):
    """Only declared issuee registry fields opt an issuance request into setup."""
    properties = schema.get('properties', {})
    attribute = credentialing.schema_detail(properties.get('a'))
    return bool('rd' in properties and attribute
                and {'i', 'rd'} <= attribute.get('properties', {}).keys())


def request_registry(vault, request, hab):
    """Verify the registry named by an authenticated issuance Apply."""
    if (request is None or request.route != '/ipex/apply'
            or not vault.exc.complete(request.said) or request.sad['ri'] != hab.pre):
        raise ValueError('Expected an authenticated credential request addressed to this issuer')
    regk = request.sad['a'].get('preg')
    if regk is None:
        return None
    if not isinstance(regk, str) or not regk:
        raise ValueError('Invalid requested presentation registry')
    Saider(qb64=regk)
    _check_presentation_registry(vault, hab, regk, request.pre)
    return regk


def _check_presentation_registry(vault, hab, regk, owner):
    worker = vault.registry_evidence
    if worker is not None and not worker.ensure(regk, hab):
        if worker.observer_url:
            raise credentialing.RegistryCheckPending(regk, 'fetch', 'Waiting for presentation registry evidence.')
        raise kering.MissingChainError('Presentation registry evidence is pending')
    rip = vault.rgy.store.seqEvent(regk, 0)
    if rip is None:
        raise ValueError('Presentation registry evidence is missing')
    if rip.said != regk or rip.israid != owner:
        raise ValueError('The presentation registry does not belong to the requester')
    regeventing.vet(rip=rip, db=vault.hby.db)


def check_requested_registry(request, credential):
    """Require the original issuance request's registry on the origin credential."""
    regk = request.sad['a'].get('preg') if request and request.route == '/ipex/apply' else None
    if regk is None:
        return
    declarations = ipexing.IpexHandler._presentationRegistries(credential)
    if credential.israid != request.sad['ri'] or declarations != [(request.pre, regk)]:
        raise ValueError('The credential does not use the requested presentation registry')


def _issuance_request(vault, exn):
    """Follow accepted exchange predecessors to the initiating Apply."""
    while exn is not None and exn.route != '/ipex/apply':
        exn = vault.hby.db.exns.get((exn.sad.get('p', ''),)) if exn.sad.get('p', '') else None
    return exn


class RequestCredentialDoer(doing.DoDoer):
    """Create one registry and retain one signed Apply across preparation retries."""

    def __init__(self, vault, hab, recipient, schema, *, disclosure_plan=None, ax=None, codes=None):
        _require_vault(vault, hab)
        _require_route(vault, hab, recipient)
        schemer = vault.hby.db.schema.get((schema,))
        if schemer is None or not requests_presentation_registry(schemer.sed):
            raise ValueError('This credential type does not declare a presentation registry')
        if isinstance(hab, GroupHab):
            raise ValueError('Choose an individual local identifier')
        record = CredentialRequest(hab.pre, recipient, schema,
                                   disclosure_plan if disclosure_plan is not None else [[[schema, '/', []]]], ax)
        request_id = uuid.uuid4().hex
        for (key,), saved in vault.db.requests.getTopItemIter():
            if not saved.submitted and (saved.sender, saved.recipient, saved.schema, saved.plan, saved.ax) == (
                    record.sender, record.recipient, record.schema, record.plan, record.ax):
                request_id, record = key, saved
                break
        if any(isinstance(doer, RequestCredentialDoer) and not doer.done and doer.request_id == request_id
               for doer in vault.doers):
            raise ValueError('This request is already being prepared')
        vault.db.requests.put((request_id,), record)
        self.vault, self.hab, self.record = vault, hab, record
        self.request_id, self.codes = request_id, codes
        self.error, self.said = '', ''
        self.stage = ''
        super().__init__(doers=[doing.doify(self.requestDo)])

    def _progress(self, stage):
        if stage != self.stage:
            self.stage = stage
            self.vault.signals.emit_doer_event('RequestCredential', 'progress',
                                               {'request': self.request_id, 'stage': stage})

    def requestDo(self, tymth=None, tock=0.0, **kwa):
        from locksmith.core.registries import CreateRegistryDoer

        self.wind(tymth)
        yield self.tock
        worker = None
        try:
            _require_vault(self.vault, self.hab)
            record = self.record
            if not record.stream:
                name = 'request-' + self.request_id
                registry = self.vault.rgy.registryByName(name)
                if registry is None or self.vault.db.registry_creations.get((name,)) is not None:
                    worker = CreateRegistryDoer(self.vault, self.hab, name, codes=self.codes)
                    self.codes = None
                    self.extend([worker])
                    while not worker.done:
                        self._progress(worker.stage)
                        yield self.tock
                    self._progress(worker.stage)
                    if worker.error:
                        raise ValueError(worker.error)
                    registry = worker.registry
                exn, atc = ipexing.apply(self.hab, record.recipient, '',
                                         modifiers={'dp': record.plan}, attrs={'preg': registry.regk},
                                         ax=record.ax, kind=kering.Kinds.json)
                record.stream = (exn.raw + atc).decode()
                self.vault.db.requests.pin((self.request_id,), record)
            exn = SerderKERI(raw=record.stream.encode())
            atc = record.stream.encode()[exn.size:]
            self._progress('sending')
            self.said = submit(self.vault, self.hab, exn, atc)
            record.submitted = True
            self.vault.db.requests.pin((self.request_id,), record)
            self.vault.signals.emit_doer_event('RequestCredential', 'submitted',
                                               {'request': self.request_id, 'said': self.said})
        except Exception as ex:
            self.error = str(ex)
            self.vault.signals.emit_doer_event('RequestCredential', 'failed',
                                               {'request': self.request_id, 'error': self.error})
        finally:
            if worker is not None:
                self.remove([worker])


def _active_authorization(vault, said, hab):
    view, _, _, nodes = _credential_evidence(vault, said, hab)
    auth = SerderACDC(sad=view['sad'])
    sedi.check_authorization(auth)
    return auth, nodes, view['artifacts']


def request_copies(vault, authorization):
    """Start or resume a batch only at the holder's request."""
    _require_vault(vault)
    batch = vault.db.bulk.get((authorization,))
    if not batch or not batch.admit or not batch.active:
        raise ValueError('No authorized copies are waiting.')
    batch.requested = True
    for item in batch.pending.values():
        item.error = ''
    vault.db.bulk.pin((authorization,), batch)
    vault.signals.emit_doer_event('Ipex', 'bulk_changed', {'said': authorization})


def stop_copies(vault, authorization):
    """Retire unused identifiers without deleting verified copies or reusing indices."""
    _require_vault(vault)
    batch = vault.db.bulk.get((authorization,))
    if batch and batch.active:
        batch.stopped = True
        vault.db.bulk.pin((authorization,), batch)
        for item in batch.pending.values():
            if not item.request:
                continue
            said = SerderKERI(raw=item.agreement.encode()).said if item.agreement else item.request
            record = vault.db.outbox.get((said,))
            if record and record.status in ('pending', 'failed'):
                vault.db.outbox.rem((said,))
        vault.signals.emit_doer_event('Ipex', 'bulk_changed', {'said': authorization})


def _advance_copy(vault, said, batch, aid):
    """Follow one signed exchange without waiting for sibling acknowledgments."""
    item = batch.pending[aid]
    hab = vault.hby.habByPre(aid)
    if not hab:
        raise ValueError('The authorized identifier is no longer in this vault.')
    db = vault.hby.db
    if not item.request:
        primary = credentialing.primary_core(vault, batch.primary)
        auth, nodes, _ = _active_authorization(vault, said, vault.hby.habByPre(primary['a']['i']))
        admit = db.exns.get((batch.admit,))
        if not admit or admit.pre != primary['i'] or auth.iseaid != admit.pre:
            raise kering.ValidationError('The authorization does not match the original issuer.')
        keys = vault.db.grant_keys.get((admit.sad['p'],))
        if not keys or not keys.salt:
            return
        _require_route(vault, hab, admit.pre)
        attrs = auth.sad['a']
        position = batch.aids.index(aid)
        if (attrs['aids'] != batch.aids or attrs['aids'][position] != hab.pre
                or int(attrs['index'], 16) != batch.index or auth.sad['e']['primary']['n'] != batch.primary):
            raise kering.ValidationError('The identifier is not authorized.')
        preg = {'preg': attrs['prds'][position]} if 'prds' in attrs else None
        nodes.pop(said)
        plan = _issuance_plan(_disclosure_plan(batch.primary, nodes))
        apply, atc = ipexing.apply(hab, admit.pre, '', attrs=preg, ax=[True],
                                   modifiers={'dp': plan},
                                   kind=kering.Kinds.json)
        prepare(vault, hab, apply, atc)
        item.request = apply.said
        vault.db.bulk.pin((said,), batch)
        submit(vault, hab, apply, atc)
        return
    request = db.exns.get((item.request,))
    if not request or request.route != '/ipex/apply' or request.pre != hab.pre:
        raise kering.ValidationError('The saved bulk request is missing or invalid.')
    if error := exchange_error(vault, request):
        raise kering.ValidationError(error)
    if not vault.db.outbox.get((item.request,)):
        submit(vault, hab, request, b'')
    parent = item.request
    if item.agreement:
        raw = item.agreement.encode()
        agree = SerderKERI(raw=raw)
        if not vault.db.outbox.get((agree.said,)):
            submit(vault, hab, agree, raw[agree.size:])
        parent = agree.said
    reply = db.erpy.get((parent,))
    if not reply:
        return
    message = db.exns.get((reply.qb64,))
    if (not message or message.sad.get('p') != parent or message.sad['ri'] != hab.pre
            or message.pre != request.sad['ri']):
        raise kering.ValidationError('Unexpected reply to the bulk request.')
    if message.route == '/ipex/offer' and not item.agreement:
        # A presentation or metadata-only Offer must never trigger consent.
        preview = exchanging.loadParsedNestedSubstreams(vault.hby, message.said)
        if not preview or not sedi.is_copy(preview[0].serder.sad) or preview[0].serder.iseaid != hab.pre:
            raise kering.ValidationError('Expected an issuance Offer for the requested copy.')
        respond(vault, message.said, 'Agree')
    elif message.route == '/ipex/grant' and item.agreement:
        if not vault.db.receipts.get((hab.pre, message.said)):
            copy = grant_credential(vault, message.said)
            if (not sedi.is_copy(copy.sad) or copy.iseaid != hab.pre or copy.regid != item.registry
                    or message.sad['a'] != {'m': message.sad['a'].get('m'), 'ax': [True], 'o': [copy.said]}
                    or message.sad['q'] not in (request.sad['q'], {'dp': [[]]})):
                raise kering.ValidationError('The Grant does not match the requested copy.')
            respond(vault, message.said, 'Admit')
    else:
        raise kering.ValidationError('The issuer did not complete the requested exchange.')


def _copy_disclosure(vault, auth, nodes, request, regid):
    """Both parties derive the same bare copy and authority from the admitted template."""
    primary = nodes.pop(auth.sad['e']['primary']['n'])
    nodes.pop(auth.said)
    attrs = auth.sad['a']
    position = attrs['aids'].index(request.pre)
    preg = request.sad['a'].get('preg')
    if 'preg' in request.sad['a'] and ('prds' not in attrs or attrs['prds'][position] != preg):
        raise kering.ValidationError('The requested presentation registry is not authorized.')
    reserved = (auth.regid, attrs.get('rd'), primary['rd'], primary['a'].get('rd'), *attrs.get('prds', ()))
    if not regid or regid in reserved:
        raise kering.ValidationError('This copy must have its own registry.')
    copy = sedi.core_copy(primary, sedi.bulk_salt(vault, auth.said), int(attrs['index'], 16) + position,
                          request.pre, regid, preg)
    credentialing.validate_schema(vault, copy)
    nodes[copy.said] = copy.sad
    return _issuance_disclosure(copy.said, _disclosure_plan(copy.said, nodes), nodes)


def offer_copy(vault, hab, regid, apply_said):
    """Offer only a regenerated Core for the signer of an authorized Apply."""
    _require_vault(vault, hab)
    request = vault.hby.db.exns.get((apply_said,))
    if (not request or request.route != '/ipex/apply' or request.sad['ri'] != hab.pre
            or not vault.exc.complete(apply_said) or request.sad['a'].get('ax') != [True]
            or set(request.sad['a']) - {'m', 'ax', 'preg'}):
        raise kering.ValidationError('Expected a signed Apply from the authorized identifier.')
    aid = request.pre
    assignment = vault.db.copy_authorizations.get((hab.pre, aid))
    if not assignment:
        raise kering.ValidationError('No accepted authorization for this identifier.')
    auth, nodes, _ = _active_authorization(vault, assignment.authorization, hab)
    origin, artifacts, plan = _copy_disclosure(vault, auth, nodes, request, regid)
    if request.sad['q'] != {'dp': plan}:
        raise kering.ValidationError('Unexpected disclosure in the signed Apply.')
    if assignment.offer:
        saved = vault.hby.db.exns.get((assignment.offer,))
        if not saved or saved.sad.get('p') != apply_said or saved.sad['a']['o'] != [origin.said]:
            raise kering.ValidationError('This identifier already has a different Offer.')
        return submit(vault, hab, saved, b'')
    if 'Offer' not in responses(vault, request):
        raise kering.ValidationError('The Apply is no longer open.')
    rip = vault.rgy.store.headEvent(regid)
    if (not rip or rip.sn or rip.israid != hab.pre or regid not in vault.rgy.regs or regid not in vault.rgy.sitProofs
            or any(entry.registry == regid for _, entry in vault.db.copy_authorizations.getTopItemIter())):
        raise kering.ValidationError('This copy must have its own registry.')
    _require_route(vault, hab, aid)
    preg = {'preg': request.sad['a']['preg']} if 'preg' in request.sad['a'] else None
    offer, atc = ipexing.offer(hab, '', origin, artifacts=artifacts, apply=request, attrs=preg,
                               modifiers={'dp': plan}, ax=[True], kind=kering.Kinds.json)
    prepare(vault, hab, offer, atc)
    assignment.offer, assignment.registry = offer.said, regid
    vault.db.copy_authorizations.pin((hab.pre, aid), assignment)
    return submit(vault, hab, offer, atc)


def issue_copy(vault, hab, agree_said):
    """Stage the agreed copy. The issuer must finalize its SIT batch before submission."""
    _require_vault(vault, hab)
    agree = vault.hby.db.exns.get((agree_said,))
    if agree is None or agree.route != '/ipex/agree' or 'Grant' not in responses(vault, agree):
        raise kering.ValidationError('Expected a live signed Agree.')
    assignment = vault.db.copy_authorizations.get((hab.pre, agree.pre))
    if not assignment or agree.sad['ri'] != hab.pre or assignment.offer != agree.sad['p']:
        raise kering.ValidationError('The Agree does not answer the authorized Offer.')
    auth, nodes, proofs = _active_authorization(vault, assignment.authorization, hab)
    request = _issuance_request(vault, agree)
    copy, artifacts, plan = _copy_disclosure(vault, auth, nodes, request, assignment.registry)
    offer = vault.hby.db.exns.get((assignment.offer,))
    if offer.sad['a']['o'] != [copy.said]:
        raise kering.ValidationError('The agreed credential changed.')
    registrar = Registrar(vault.rgy)
    proof = vault.rgy.sitProofs.get(copy.regid)
    if not proof:
        raise kering.MissingChainError('Waiting for the issuer to recover the child registry inclusion proof.')
    head, published = registrar.privateHead(proof.master.said, copy.regid)
    if not head or (not published and not head.sn):
        raise kering.MissingChainError('Waiting for the registrar to recover the published batch.')
    if head.sn:
        raise kering.ValidationError('This registry has already issued a copy.')
    grant, atc = ipexing.grant(hab, agree.pre, 'Issue copy', origin=copy,
                               artifacts=[proofs[node.said] for node in artifacts],
                               agree=agree, modifiers={'dp': plan}, ax=[True])
    salt = sedi.registry_salt(sedi.bulk_salt(vault, auth.said), assignment.index, copy.regid)
    _, update = registrar.issue(copy.regid, copy, salt=salt, slow=False)
    return grant, atc, update


def _verify_copy_state(vault, grant, copy):
    """Attached proofs cannot substitute for opening the authorized child independently."""
    store = vault.rgy.store
    head = store.headEvent(copy.regid)
    if not head or not head.sn:
        raise kering.MissingChainError('Waiting for the child registry update.')
    for sn in range(head.sn + 1):
        event = store.seqEvent(copy.regid, sn)
        if not event or event.said not in vault.rgy.sitProofs:
            raise kering.MissingChainError('Waiting for verified child registry inclusion.')
    proofs = sedi.copy_openings(vault, grant)
    if not proofs or credentialing.credential_state(vault, copy, blinders=proofs).state != 'issued':
        raise kering.ValidationError('The authorized registry salt does not open an issued copy.')


def _copy_offer(vault, offer, grant=None):
    """Bind a direct issuance to its authorized AID and exact Offer."""
    preview = exchanging.loadParsedNestedSubstreams(vault.hby, offer.said)
    aid = offer.sad['ri']
    copy = preview[0].serder if preview else None
    if grant is None and (not copy or not sedi.is_core(copy.sad) or copy.iseaid == offer.pre):
        return None  # Ordinary presentation by a holder.
    for (said,), batch in vault.db.bulk.getTopItemIter():
        if aid in batch.aids:
            break
    else:
        if grant is None and not sedi.is_copy(copy.sad):
            return None
        raise kering.ValidationError('No admitted authorization for this Core SEDI copy.')
    item = batch.pending.get(aid)
    if not batch.admit or not batch.active or not item:
        raise kering.ValidationError('No active authorization for this copy.')
    if (not copy or not item.request or offer.sad.get('p') != item.request
            or not issuer_delivery(offer.pre, aid, copy)):
        raise kering.ValidationError('The copy does not match the issuer Offer.')
    primary = credentialing.primary_core(vault, batch.primary)
    auth, nodes, _ = _active_authorization(vault, said, vault.hby.habByPre(primary['a']['i']))
    request = vault.hby.db.exns.get((item.request,))
    origin, artifacts, plan = _copy_disclosure(vault, auth, nodes, request, copy.regid)
    if origin.raw != copy.raw or (grant is not None and grant.raw != origin.raw):
        raise kering.ValidationError('The copy does not match the authorized Core SEDI.')
    attrs = {'m': offer.sad['a'].get('m'), 'ax': [True], 'o': [origin.said]}
    if 'rd' in copy.sad['a']:
        attrs['preg'] = copy.sad['a']['rd']
    if (offer.sad['a'] != attrs or offer.sad['q'] != {'dp': plan}
            or [item.serder.said for item in preview] != [origin.said, *(node.said for node in artifacts)]):
        raise kering.ValidationError('Unexpected terms or disclosure in the copy Offer.')
    if (item.offer or grant is not None) and item.offer != offer.said:
        raise kering.ValidationError('The issuer Offer changed.')
    for _, saved in vault.db.bulk.getTopItemIter():
        if (copy.regid in saved.registries.values()
                or any(other.registry == copy.regid and other.offer != offer.said for other in saved.pending.values())):
            raise kering.ValidationError('This copy must have its own registry.')
    item.offer, item.registry = offer.said, copy.regid
    return said, batch, item


def start(vault, hab, recipient, action, message='', *, schema=None, credential_said=None, ax=None,
          disclosure_plan=None):
    """Start a schema request or a credential offer after explicit consent."""
    _require_vault(vault, hab)
    if not recipient or recipient == hab.pre:
        raise ValueError('Choose another identifier for this exchange')
    _require_route(vault, hab, recipient)
    if action == 'Apply':
        if not schema or vault.hby.db.schema.get((schema,)) is None:
            raise ValueError('Choose a loaded schema')
        exn, atc = ipexing.apply(hab, recipient, message,
                                 modifiers={'dp': disclosure_plan if disclosure_plan is not None else [[[schema, '/', []]]]}, ax=ax,
                                 kind=kering.Kinds.json)
    elif action == 'Offer':
        _, _, plan, nodes = _credential_evidence(vault, credential_said, hab)
        origin, artifacts, plan = _offer_disclosure(
            hab.pre, recipient, credential_said, plan, nodes)
        if artifacts is None and disclosure_plan is not None:
            plan = disclosure_plan
        exn, atc = ipexing.offer(hab, message, origin, artifacts=artifacts, recp=recipient,
                                 modifiers={'dp': plan}, ax=ax,
                                 kind=kering.Kinds.json)
    else:
        raise ValueError('Start with Apply or Offer')
    return submit(vault, hab, exn, atc)


def _legacy_opener_error(vault, exn, *, sending=False):
    # Keripy checks the immediate parent of an incoming reply. Later stages can
    # continue if both peers already accepted the first reply before upgrading.
    if sending and exn is not None and (prior := exn.sad.get('p')):
        exn = vault.hby.db.exns.get((prior,))
    if exn is not None and exn.ilk == kering.Ilks.exn and not exn.sad.get('p'):
        return 'This exchange uses an older message format. Start a new exchange to continue.'
    return None


def exchange_error(vault, exn, *, sending=False):
    """Explain why Keripy cannot continue or deliver this saved exchange."""
    if (sending and exn and exn.route == '/ipex/grant' and (origins := exn.sad['a'].get('o'))
            and (batch := vault.db.bulk.get((origins[0],))) and batch.stopped):
        return 'This copy request was stopped.'
    if sending and exn and exn.route == '/ipex/apply':
        # A transport in flight at Stop can still time out and retry.
        for _, batch in vault.db.bulk.getTopItemIter():
            if batch.stopped and (item := batch.pending.get(exn.pre)) and item.request == exn.said:
                return 'This copy request was stopped.'
    return _legacy_opener_error(vault, exn, sending=sending) or expiry_error(vault, exn)


def expiry_error(vault, exn):
    """Explain an expired exchange using the wallet's native KRAM policy."""
    kramer = vault.kvy.kramer
    if exn is None or kramer is None or not kramer.enabled:
        return None
    seen = set()
    while exn.sad.get('p', ''):
        if exn.said in seen:
            return None  # Leave incomplete or damaged chains to protocol validation.
        seen.add(exn.said)
        exn = vault.hby.db.exns.get((exn.sad.get('p', ''),))
        if exn is None:
            return None
    # Vault uses one policy for all IPEX routes. The saved opener remains
    # available after KRAM has pruned its transaction cache.
    policy = vault.hby.db.kramCTYP.get('~')
    age = (helping.nowUTC() - helping.fromIso8601(exn.stamp)).total_seconds() * 1000
    if age <= policy.xl:
        return None
    if exn.route == '/ipex/apply':
        if exn.pre in vault.hby.prefixes:
            return 'This request has expired. Send a new request to continue.'
        return ('This request has expired. Ask the requester to send a new request. '
                'You can reuse the existing credential.')
    if exn.pre in vault.hby.prefixes:
        return 'This exchange has expired. Start a new offer using the existing credential.'
    return 'This exchange has expired. Ask the sender to start a new offer.'


def responses(vault, exn):
    """Return decisions available to the local recipient of a saved message."""
    if (exn is None or exn.sad['ri'] not in vault.hby.prefixes
            or vault.hby.db.erpy.get((exn.said,)) is not None
            or exchange_error(vault, exn)):
        return []
    match exn.route:
        case '/ipex/apply':
            return ['Offer', 'Grant', 'Spurn']
        case '/ipex/offer':
            return ['Agree', 'Spurn']
        case '/ipex/agree':
            return ['Grant', 'Spurn']
        case '/ipex/grant':
            return ['Admit', 'Spurn'] if not exn.sad.get('p', '') else ['Admit']
    return []


def anchor_error(hab):
    """Return why this wallet cannot prepare an IPEX KEL anchor, if any."""
    if not hab.kever.prefixer.transferable:
        return 'This step requires an identifier that supports KEL anchoring.'
    return None


def respond(vault, said, action, message='', credential_said=None, disclosure_plan=None, codes=None):
    """Validate the current decision before building and saving one response."""
    _require_vault(vault)
    prior = vault.hby.db.exns.get((said,))
    if error := exchange_error(vault, prior):
        raise kering.ValidationError(error)
    if action not in responses(vault, prior):
        raise ValueError('This exchange has changed. Review its current status.')
    hab = vault.hby.habByPre(prior.sad['ri'])
    if action in ('Agree', 'Grant') and prior.sad['a'].get('ax', [False])[0]:
        if error := anchor_error(hab):
            raise kering.ValidationError(error)
    if action == 'Admit':
        exn, _ = admit(vault, hab, said, message, send=True)
        if vault.db.receipts.get((hab.pre, said)).status == 'accepted':
            vault.signals.emit_doer_event('Ipex', 'accepted', {'said': exn.said})
        return exn.said
    _require_route(vault, hab, prior.pre, reply=action != 'Spurn')
    if action in ('Offer', 'Grant'):
        view, artifacts, plan, nodes = _credential_evidence(vault, credential_said, hab)
        issuance_request = _issuance_request(vault, prior)
        credential = SerderACDC(sad=view['sad'])
        check_requested_registry(issuance_request, credential)
        request = (vault.hby.db.exns.get((prior.sad.get('p', ''),))
                   if prior.route == '/ipex/agree' else prior)
        schema = request_schema(request)
        if request.sad['q'].get('dp') not in (None, [[]]) and schema is None:
            raise ValueError('This disclosure plan does not identify one origin credential')
        offered = request.sad['a'].get('o', []) if request.route == '/ipex/offer' else []
        if offered:
            previews = exchanging.loadParsedNestedSubstreams(vault.hby, request.said)
            metadata = previews and previews[0].serder.sad.get('u') == ''
            if not metadata and credential_said != offered[0]:
                raise ValueError('Grant must disclose the credential identified by the Offer')
        actual = view['sad']['s']
        actual = actual if isinstance(actual, str) else actual['$id']
        if schema and schema != actual:
            raise ValueError('The credential does not match the requested schema')
        requested = request.sad['q'].get('dp', [[]])
        if schema:
            plan[0][0][2] = requested[0][0][2]
        if action == 'Offer':
            origin, offer_artifacts, plan = _offer_disclosure(
                hab.pre, prior.pre, credential_said, plan, nodes)
            if offer_artifacts is None and disclosure_plan is not None:
                plan = disclosure_plan
            exn, atc = ipexing.offer(hab, message, origin, artifacts=offer_artifacts, apply=prior,
                                    modifiers={'dp': plan}, ax=prior.sad['a'].get('ax'),
                                    attrs={'preg': issuance_request.sad['a']['preg']}
                                    if issuance_request and 'preg' in issuance_request.sad['a'] else None,
                                    kind=kering.Kinds.json)
        else:
            proof, artifacts, _, nodes = _disclose_evidence(view, artifacts, nodes, requested)
            registries = presentation_registries(vault, hab.pre, prior.pre, credential_said,
                                                 [SerderACDC(sad=sad) for sad in nodes.values()])
            link = {'apply': prior} if prior.route == '/ipex/apply' else {'agree': prior}
            exn, atc = ipexing.grant(hab, prior.pre, message, proof, artifacts=artifacts,
                                    modifiers={'dp': [[]]}, ax=prior.sad['a'].get('ax'),
                                    kind=kering.Kinds.json, anchorers=[] if registries else None, **link)
    elif action == 'Agree':
        request = _issuance_request(vault, prior)
        entry = _copy_offer(vault, prior)
        if request and 'preg' in request.sad['a'] and prior.sad['a'].get('preg') != request.sad['a']['preg']:
            raise ValueError('The offer does not confirm the requested presentation registry')
        if entry and entry[2].agreement:
            raw = entry[2].agreement.encode()
            exn = SerderKERI(raw=raw)
            atc = raw[exn.size:]
        else:
            exn, atc = ipexing.agree(hab, message, prior, kind=kering.Kinds.json)
            if entry:
                authorization, batch, item = entry
                item.agreement = (exn.raw + atc).decode()
                vault.db.bulk.pin((authorization,), batch)
    else:
        exn, atc = ipexing.spurn(hab, message, prior, kind=kering.Kinds.json)
    return submit(vault, hab, exn, atc, codes=codes)


def _history_keys(store):
    """Read pages of keys without holding an LMDB transaction between yields."""
    last = None
    while True:
        with store.db.env.begin() as txn, txn.cursor(store.sdb) as cursor:
            if last is not None and not cursor.set_range(last + b'\0'):
                return
            keys = list(islice(cursor.iternext(values=False), 128))
        if not keys:
            return
        for key in keys:
            yield tuple(key.decode().split(store.sep))
        last = keys[-1]


def iter_exchanges(vault, *, root_said=None):
    """Yield a saved exchange or None for each history record checked.

    The root fixes credential direction. Reply links fix stage; signed dates
    are display metadata and never select a winner.
    """
    _require_vault(vault)
    db = vault.hby.db

    def lookup(said):
        exn = db.exns.get((said,))
        if (exn is not None and exn.pvrsn.major == 2 and exn.route.startswith('/ipex/')
                and {exn.pre, exn.sad['ri']} & vault.hby.prefixes):
            return exn
        return None

    visited = set()
    roots = ((root_said,),) if root_said is not None else _history_keys(db.exns)
    for (said,) in roots:
        if said in visited or (root := lookup(said)) is None:
            yield None
            continue
        prior = root.sad.get('p', '')
        if prior and lookup(prior) is not None:
            if root_said is not None:
                return
            yield None
            continue
        chain, tip = [], root
        problem = 'Earlier message is missing.' if prior else ''
        while tip.said not in visited:
            visited.add(tip.said)
            chain.append(tip)
            reply = db.erpy.get((tip.said,))
            if reply is None:
                break
            child = lookup(reply.qb64)
            if child is None or child.said in visited:
                problem = 'Saved reply history is incomplete.'
                break
            tip = child
        sender, recipient = root.pre, root.sad['ri']
        if root.route == '/ipex/apply':
            sender, recipient = recipient, sender
        submissions = {msg.said: record for msg in chain
                       if (record := vault.db.outbox.get((msg.said,))) is not None}
        receipts = []
        for msg in chain:
            if msg.route == '/ipex/grant':
                keys = (msg.sad['ri'], msg.said)
                if (record := vault.db.receipts.get(keys)) is not None:
                    receipts.append((keys, record))
        expired = (expiry_error(vault, tip)
                   if not problem and tip.route not in ('/ipex/admit', '/ipex/spurn') else None)
        problem = problem or expired or _legacy_opener_error(vault, tip) or ''
        issuing = None
        if (root.route == '/ipex/apply' and tip.route in ('/ipex/apply', '/ipex/agree', '/ipex/grant')
                and tip.said not in submissions):
            assigned = vault.db.copy_authorizations.get((sender, recipient))
            if assigned and assigned.request == root.said:
                issuing = assigned
                problem = problem or assigned.error
        yield dict(root=root.said, messages=chain, sender=sender, recipient=recipient,
                   issuing=bool(issuing), problem=problem,
                   actions=[] if problem or issuing or _managed_copy(vault.db, tip) else responses(vault, tip),
                   expired=bool(expired), submissions=submissions, receipts=receipts)
        if root_said is not None:
            return
    # Keep damaged saved work reachable without inventing a protocol stage.
    outbox_keys = ((root_said,),) if root_said is not None else _history_keys(vault.db.outbox)
    for (said,) in outbox_keys:
        if said not in visited and lookup(said) is None and (record := vault.db.outbox.get((said,))) is not None:
            yield dict(root=said, messages=[], sender='', recipient='', actions=[],
                       problem='Saved message is missing.', submissions={said: record}, receipts=[])
        else:
            yield None
    for keys in _history_keys(vault.db.receipts):
        said = keys[1]
        if ((root_said is None or root_said == said) and said not in visited and lookup(said) is None
                and (record := vault.db.receipts.get(keys)) is not None and record.status != 'accepted'):
            yield dict(root=said, messages=[], sender='', recipient=keys[0], actions=[],
                       problem='Original grant is missing.', submissions={}, receipts=[(keys, record)])
        else:
            yield None


def exchanges(vault):
    """Read saved IPEX chains with their transport and acceptance records."""
    return [row for row in iter_exchanges(vault) if row is not None]


def _validate_credential(vault, grant, credential, nests):
    request = _issuance_request(vault, grant)
    check_requested_registry(request, credential)
    if sedi.schema_id(credential) == sedi.BULK_AUTH:
        _check_recipient(credential, grant.pre, grant.sad['ri'])
        for aid in credential.sad['a']['aids']:
            saved = vault.db.copy_authorizations.get((grant.sad['ri'], aid))
            if saved and saved.authorization != credential.said:
                raise kering.ValidationError('This identifier already has a bulk authorization.')
        edge = credential.sad['e']
        link = edge.get('primary') if isinstance(edge, Mapping) else None
        core = next((node.serder for node in nests if isinstance(link, Mapping) and node.serder.said == link.get('n')), None)
        if (not core or not core.regid or sedi.schema_id(core) != sedi.BESPOKE_SOURCES['core'] or link.get('o') != 'I2I'
                or link.get('s') != sedi.BESPOKE_SOURCES['core']
                or core.iseaid != grant.pre or core.israid != grant.sad['ri']
                or not isinstance(core.sad['a'], Mapping) or core.sad['a'].get('primary') is not True):
            raise kering.ValidationError('The authorization must link the holder to the original Core SEDI.')
        sedi.core_template(core.sad)
        attrs = credential.sad['a']
        start = int(attrs['index'], 16)
        for _, assigned in vault.db.copy_authorizations.getTopItemIter(keys=(grant.sad['ri'],)):
            if assigned.primary == core.said and assigned.authorization != credential.said and assigned.index >= start:
                raise kering.ValidationError('The authorization reuses a Core SEDI index.')
        # Request every branch together, then resume the same acceptance decision.
        pending = None
        for aid, regk in zip(attrs['aids'], attrs.get('prds', [])):
            try:
                _check_presentation_registry(vault, vault.hby.habByPre(grant.sad['ri']), regk, aid)
            except credentialing.RegistryCheckPending as check:
                pending = check
        if pending:
            raise pending
    prior = vault.hby.db.exns.get((grant.sad.get('p', ''),)) if grant.sad.get('p', '') else None
    if prior and prior.route == '/ipex/agree':
        prior = vault.hby.db.exns.get((prior.sad.get('p', ''),))
    direct_copy = sedi.is_copy(credential.sad) and credential.iseaid == grant.sad['ri']
    if direct_copy:
        if (not request or prior is None or prior.route != '/ipex/offer'
                or not issuer_delivery(grant.pre, grant.sad['ri'], credential)):
            raise kering.ValidationError('A Core SEDI copy requires an authorized issuer Offer.')
        _copy_offer(vault, prior, credential)
        _verify_copy_state(vault, grant, credential)
    expected = request_schema(prior) if prior else None
    actual = credential.schema if isinstance(credential.schema, str) else credential.schema['$id']
    if expected and actual != expected:
        raise kering.ValidationError('The disclosed credential does not match the agreed schema')
    for nest in nests:
        credentialing.validate_schema(vault, nest.serder)
        # Direct copies use the issuer's private evidence. Later presentations use the observer.
        if direct_copy and nest.serder.said == credential.said:
            continue  # _verify_copy_state checked this binding with only derived proofs.
        credentialing.require_registry_evidence(vault, nest.serder, vault.hby.habByPre(grant.sad['ri']))
        state = credentialing.authentication(vault, nest)
        if state['et'] not in ('issued', 'authenticated'):
            raise kering.ValidationError(f"Credential state is {state['et']}, not issued")


def _pending_anchors(vault, exn):
    """Load unreceipted local anchors from the retained native source seals."""
    pending = []
    for (_, pre), (_, diger) in vault.hby.db.ests.getTopItemIter(keys=(exn.said, '')):
        if pre not in vault.hby.prefixes:
            continue
        anchor = vault.hby.db.evts.get((pre, diger.qb64))
        if anchor is None:
            raise kering.ValidationError('Retained IPEX anchor event is missing')
        hab = vault.hby.habByPre(pre)
        threshold = hab.kvy.fetchEstEvent(pre, anchor.sn).bner.num
        if len(vault.hby.db.wigs.get((pre, anchor.said))) < threshold:
            pending.append((hab, anchor))
    return pending


def _finish_receipt(vault, pre, grant_said, receipt, restore=False):
    """Reconcile native evidence, the send permission and wallet membership."""
    grant = vault.hby.db.exns.get((grant_said,))
    reply = vault.hby.db.erpy.get((grant_said,))
    exn = vault.hby.db.exns.get((reply.qb64,)) if reply else None
    if (grant is None or grant.route != '/ipex/grant' or grant.sad['ri'] != pre
            or exn is None or exn.route != '/ipex/admit' or exn.pre != pre
            or exn.sad['ri'] != grant.pre or exn.sad.get('p', '') != grant_said
            or (receipt.admit and receipt.admit != exn.said)):
        raise kering.ValidationError('Acceptance preparation is incomplete; a new exchange may be required')
    credential, nests = grant_evidence(vault, grant_said)
    if credential.said != receipt.credential:
        raise kering.ValidationError('Acceptance does not match the grant credential')
    stream = exchanging.serializeMessage(vault.hby, exn.said)
    if receipt.status != 'accepted':
        accepted = vault.db.accepted.get((credential.said,))
        # Inventory can commit before the final receipt write is interrupted.
        if (accepted is None or accepted.grant != grant_said
                or accepted.admit != exn.said):
            try:
                _validate_credential(vault, grant, credential, nests)
            except credentialing.RegistryCheckPending:
                # The scheduler can resume the signed Admit even before the outbox write.
                if not receipt.admit or receipt.status != 'preparing':
                    receipt.admit, receipt.status, receipt.error = exn.said, 'preparing', ''
                    vault.db.receipts.pin((pre, grant_said), receipt)
                raise
    receipt.admit = exn.said
    if receipt.send:
        vault.db.outbox.put((exn.said,), IpexSubmission())
    if receipt.status != 'accepted' and _pending_anchors(vault, exn):
        receipt.status, receipt.error = 'preparing', ''
        vault.db.receipts.pin((pre, grant_said), receipt)
        return exn, stream[exn.size:]
    if receipt.status != 'accepted' or restore:
        # Keep the original inventory provenance when another grant contains C.
        vault.db.accepted.put((credential.said,), AcceptedCredential(grant_said, exn.said,
                                                                    helping.nowIso8601()))
        if sedi.schema_id(credential) == sedi.BULK_AUTH:
            attrs = credential.sad['a']
            primary = credential.sad['e']['primary']['n']
            for index, aid in enumerate(attrs['aids'], start=int(attrs['index'], 16)):
                vault.db.copy_authorizations.put((pre, aid), CopyAuthorization(
                    authorization=credential.said, primary=primary, index=index))
    if receipt.status != 'accepted' and sedi.is_copy(credential.sad) and credential.iseaid == pre:
        for keys, batch in vault.db.bulk.getTopItemIter():
            if (item := batch.pending.get(pre)) and item.registry == credential.regid:
                batch.registries[pre] = batch.pending.pop(pre).registry
                vault.db.bulk.pin(keys, batch)
                break
    receipt.status, receipt.error = 'accepted', ''
    vault.db.receipts.pin((pre, grant_said), receipt)
    return exn, stream[exn.size:]


def admit(vault, hab, grant_said, message='', *, send=False, issue_copies=False):
    """Record consent, retain one admit and optionally authorize its delivery."""
    _require_vault(vault, hab)
    grant = vault.hby.db.exns.get((grant_said,))
    if grant is None or grant.route != '/ipex/grant' or grant.sad['ri'] != hab.pre:
        raise kering.ValidationError('Grant is not addressed to the selected identifier')
    if send:
        _require_route(vault, hab, grant.pre, reply=False)
    reply = vault.hby.db.erpy.get((grant_said,))
    if not reply and (error := exchange_error(vault, grant)):
        raise kering.ValidationError(error)
    if reply:
        saved = vault.hby.db.exns.get((reply.qb64,))
        if saved is None or saved.route != '/ipex/admit':
            raise kering.ValidationError('This Grant already has a terminal reply and cannot be accepted')
    receipt = vault.db.receipts.get((hab.pre, grant_said))
    if receipt is None:
        credential, nests = grant_evidence(vault, grant_said)
        accepted = vault.db.accepted.get((credential.said,))
        if accepted is not None and accepted.grant == grant_said:
            # Earlier V2 vaults saved acceptance without a separate receipt.
            receipt = GrantReceipt(credential=credential.said, admit=accepted.admit,
                                   send=send, status='accepted')
            return _finish_receipt(vault, hab.pre, grant_said, receipt, restore=True)
        if grant.sad['a'].get('ax', [False])[0] and vault.hby.db.erpy.get((grant_said,)) is None:
            if error := anchor_error(hab):
                raise kering.ValidationError(error)
        _validate_credential(vault, grant, credential, nests)
        if sedi.schema_id(credential) == sedi.BULK_AUTH:
            # A different Grant would establish a different salt for the same authorization.
            if accepted or any(r.credential == credential.said for _, r in vault.db.receipts.getTopItemIter(keys=(hab.pre,))):
                raise kering.ValidationError('This authorization already has a Grant. Retry the original exchange.')
            sedi.answer_query(vault, grant, credential.regid)
        receipt = GrantReceipt(credential=credential.said, send=send, issue_copies=issue_copies)
        # Save consent before the native builder can create an AX anchor.
        vault.db.receipts.put((hab.pre, grant_said), receipt)
        if vault.hby.db.erpy.get((grant_said,)) is None:
            blinders = credentialing.grant_openings(vault, grant)
            exn, atc = ipexing.admit(hab, message, grant, kind=kering.Kinds.json, blinders=blinders)
            for proof in blinders:
                vault.db.openings.put((grant.said, proof.said), proof.data)
            prepare(vault, hab, exn, atc)
    elif send and not receipt.send:
        receipt.send = True
        vault.db.receipts.pin((hab.pre, grant_said), receipt)
    # Never repeat the builder after interrupted preparation.
    return _finish_receipt(vault, hab.pre, grant_said, receipt, restore=True)


class IpexOutboxDoer(credentialing.CredentialUpdateDoer):
    """Resume saved decisions and submit one pending message at a time."""

    ScanBatch = 256
    ScanDelay = 1.0
    RecoverySeconds = 0.004

    def __init__(self, vault, **kwa):
        self.vault = vault
        self._witness_codes = {}
        self._recovery = self._recover()
        # Finish small recoveries before the vault opens. Continue larger ones on its scheduler.
        for _ in islice(self._recovery, 4):
            pass
        super().__init__(doers=[doing.doify(self.sendDo), doing.doify(self.bulkDo), doing.doify(self.issueDo)], **kwa)

    def resume_issuance(self, request, codes=()):
        """Resume a failed issuer operation with fresh, session-only witness codes."""
        _require_vault(self.vault)
        key = request.sad['ri'], request.pre
        assignment = self.vault.db.copy_authorizations.get(key)
        if not assignment or assignment.request != request.said or not assignment.error:
            raise ValueError('This issuance is no longer waiting for a retry.')
        self._witness_codes[request.said] = list(codes)
        assignment.error = ''
        self.vault.db.copy_authorizations.pin(key, assignment)
        self.vault.signals.emit_doer_event('Ipex', 'saved', {'said': request.said})

    def issueDo(self, tymth=None, tock=0.0, **kwa):
        """Process only requests the issuer agreed to fulfil at authorization."""
        vault = self.vault
        yield self.tock
        while not vault.closed:
            for key in _history_keys(vault.db.copy_authorizations):
                assignment = vault.db.copy_authorizations.get(key)
                if assignment and assignment.request and not assignment.error:
                    try:
                        yield from self._issue_requested_copy(key, assignment)
                    except (credentialing.RegistryCheckPending, PresentationBusy):
                        pass  # Wait for the registry check or the preceding Grant's reply.
                    except (kering.KeriError, OSError, ValueError) as ex:
                        assignment = vault.db.copy_authorizations.get(key)
                        assignment.error = str(ex)
                        vault.db.copy_authorizations.pin(key, assignment)
                        vault.signals.emit_doer_event('Ipex', 'saved', {'said': assignment.request})
                yield self.tock
            yield self.ScanDelay

    def _issue_requested_copy(self, key, assignment):
        vault = self.vault
        issuer, aid = key
        hab = vault.hby.habByPre(issuer)
        db = vault.hby.db
        request = db.exns.get((assignment.request,))
        if (not request or request.pre != aid or request.sad['ri'] != issuer or not hab
                or isinstance(hab, GroupHab) or anchor_error(hab)):
            raise kering.ValidationError('The authorized request requires its original local issuer.')
        if error := exchange_error(vault, request):
            raise kering.ValidationError(error)
        if assignment.offer:
            reply = db.erpy.get((assignment.offer,))
            if not reply:
                if not vault.db.outbox.get((assignment.offer,)):
                    offer_copy(vault, hab, assignment.registry, request.said)
                return
            agree = db.exns.get((reply.qb64,))
            if not agree or agree.pre != aid or agree.sad['ri'] != issuer:
                raise kering.ValidationError('The signed response to the copy Offer is missing.')
            if agree.route == '/ipex/spurn':
                assignment.request = ''
                vault.db.copy_authorizations.pin(key, assignment)
                return
        _require_route(vault, hab, aid)
        registrar = Registrar(vault.rgy)
        if assignment.offer:
            proof = vault.rgy.sitProofs.get(assignment.registry)
            if not proof:
                raise kering.MissingChainError('Missing the authorized registry inclusion.')
            master = vault.rgy.regs[proof.master.said]
            # Another child may still be waiting for witnesses on this master.
            if not assignment.grant:
                pending, _ = registrar.privateHead(master, master)
                if pending and (status := registrar.bulkStatus(master, pending.said)) and status.batch:
                    return
        receiptor = vault.receiptor
        auths = {}
        codes = self._witness_codes.pop(request.said, [])
        for entry in codes:
            witness, code = entry.split(':', 1)
            auths[witness] = f'{code}#{helping.nowIso8601()}'
        if not assignment.offer:
            auth, _, _ = _active_authorization(vault, assignment.authorization, hab)
            if 'Offer' not in responses(vault, request) or not vault.exc.complete(request.said):
                raise kering.ValidationError('Expected an open signed Apply for a copy.')
            # Reserve independent child registries together. Issuance still requires
            # a signed request and agreement from each individual identifier.
            name = 'bulk-' + auth.said
            child = None
            children = []
            for pos, pre in enumerate(auth.sad['a']['aids']):
                alias = f'{name}-{pos:x}'
                registry = vault.rgy.registryByName(alias) or registrar.makeRegistry(alias, issuer)
                if pre == aid:
                    child = registry
                if registry.head is None:
                    children.append(vault.rgy.store.event(registry.regk))
            if child is None:
                raise kering.ValidationError('The request signer is not authorized.')
            if children:
                master = vault.rgy.registryByName(name) or registrar.makeRegistry(name, issuer)
                yield from self.anchor(master, vault.rgy.store.event(master.regk), receiptor, auths)
                yield from self.anchor_batch(registrar, master, children, receiptor, auths)
            elif not registrar.publishedBatches(name):
                raise kering.MissingChainError('The issuer has not recovered this bulk registry.')
            offer_copy(vault, hab, child.regk, request.said)
            return

        if not assignment.grant:
            grant, atc, _ = issue_copy(vault, hab, agree.said)
            assignment.grant = (grant.raw + atc).decode()
            vault.db.copy_authorizations.pin(key, assignment)
        else:
            _active_authorization(vault, assignment.authorization, hab)
            raw = assignment.grant.encode()
            grant = SerderKERI(raw=raw)
            atc = raw[grant.size:]
            if grant.sad['p'] != agree.said or grant.pre != issuer or grant.sad['ri'] != aid:
                raise kering.ValidationError('The retained Grant does not match this agreement.')
        if hab.kever.wits:
            parsed, = parsing.Parser().parse(ims=bytearray(grant.raw + atc),
                                             processive=False, version=kering.Vrsn_2_0)
            for _, diger in parsed.sscs:
                anchor = db.evts.get((issuer, diger.qb64))
                if not anchor:
                    raise kering.MissingChainError('The signed Grant anchor is missing.')
                yield from self.receipt(hab, anchor, receiptor, auths)
        update, published = registrar.privateHead(master, assignment.registry)
        if not update or update.sn != 1:
            raise kering.MissingChainError('The staged copy issuance is missing.')
        if not published:
            yield from self.anchor_batch(registrar, master, [update], receiptor, auths)
        if job := _queue(vault, hab, grant, atc, codes={issuer: codes}):
            while not job.done:
                yield self.tock
            if job.error:
                if vault.exc.complete(grant.said):
                    return  # Recheck evidence on the saved Grant before queueing it.
                raise ValueError(job.error)
        credential = grant_credential(vault, grant.said)
        opening, = sedi.copy_openings(vault, grant)
        vault.db.issued.put((credential.said,), IssuedCredential(
            raw=credential.raw.decode(), blinder=opening.qb64, update=update.said, created_at=grant.stamp))
        assignment.request = assignment.grant = ''
        assignment.credential = credential.said
        vault.db.copy_authorizations.pin(key, assignment)
        vault.signals.emit_doer_event('IssueCredentialDoer', 'credential_issued', {'credential_said': credential.said})

    def bulkDo(self, tymth=None, tock=0.0, **kwa):
        yield self.tock
        while not self.vault.closed:
            for keys in _history_keys(self.vault.db.bulk):
                batch = self.vault.db.bulk.get(keys)
                if not batch or not batch.requested or not batch.admit or not batch.active:
                    yield self.tock
                    continue
                for aid in batch.pending:
                    yield self.tock
                    # A receipt or Stop may have changed the batch since the last turn.
                    current = self.vault.db.bulk.get(keys)
                    if not current or current.stopped:
                        break
                    item = current.pending.get(aid)
                    if not item or item.error:
                        continue
                    try:
                        _advance_copy(self.vault, keys[0], current, aid)
                    except kering.MissingChainError:
                        pass  # The evidence worker retries outstanding checks.
                    except (kering.KeriError, ValueError, OSError) as ex:
                        current = self.vault.db.bulk.get(keys)
                        if aid in current.pending:
                            current.pending[aid].error = str(ex)
                            self.vault.db.bulk.pin(keys, current)
                            self.vault.signals.emit_doer_event('Ipex', 'bulk_changed', {'said': keys[0]})
            yield self.ScanDelay

    def _recover(self):
        vault = self.vault
        for keys in _history_keys(vault.db.outbox):
            record = vault.db.outbox.get(keys)
            if record is not None and record.status in ('sending', 'pending'):
                status = 'pending' if record.attempts <= len(SendIpexDoer.RetryDelays) else 'failed'
                if status != record.status:
                    record.status = status
                    vault.db.outbox.pin(keys, record)
                    vault.signals.emit_doer_event('Ipex', 'saved', {'said': keys[0]})
            yield
        for keys in _history_keys(vault.db.receipts):
            receipt = vault.db.receipts.get(keys)
            # Acceptance commits last. A later decision to send can survive a
            # crash before its outbox entry is written.
            if receipt is not None and (receipt.status != 'accepted' or receipt.error or not receipt.admit
                    or (receipt.send and vault.db.outbox.get((receipt.admit,)) is None)):
                previous = receipt.status
                try:
                    _finish_receipt(vault, *keys, receipt)
                except credentialing.RegistryCheckPending:
                    pass  # The outbox worker will retry after the registry check.
                except Exception as ex:
                    receipt.error = str(ex)
                    if receipt.status != 'accepted':
                        receipt.status = 'interrupted'
                    vault.db.receipts.pin(keys, receipt)
                event = 'accepted' if receipt.status == 'accepted' and previous != 'accepted' else 'saved'
                vault.signals.emit_doer_event('Ipex', event, {'said': receipt.admit or keys[1]})
            yield

    def sendDo(self, tymth=None, tock=0.0, **kwa):
        self.wind(tymth)
        yield self.tock
        deadline = monotonic() + self.RecoverySeconds
        for _ in self._recovery:
            if monotonic() >= deadline:
                yield self.tock
                deadline = monotonic() + self.RecoverySeconds
        while not getattr(self.vault, 'closed', False):
            pending = []
            # Yield while scanning history, and close the read transaction
            # before delivery can change records or wait on the network.
            with closing(self.vault.db.outbox.getTopItemIter()) as records:
                while batch := list(islice(records, self.ScanBatch)):
                    now = helping.nowUTC().timestamp()
                    pending.extend(said for (said,), record in batch if _due(record, now))
                    yield self.tock
            with closing(self.vault.db.receipts.getTopItemIter()) as receipts:
                while batch := list(islice(receipts, self.ScanBatch)):
                    pending.extend(receipt.admit for _, receipt in batch
                                   if receipt.status == 'preparing' and receipt.admit)
                    yield self.tock
            for said in dict.fromkeys(pending):
                if getattr(self.vault, 'closed', False):
                    return
                delivery = SendIpexDoer(self.vault, said)
                self.extend([delivery])
                try:
                    while not delivery.done:
                        yield self.tock
                finally:
                    self.remove([delivery])
            yield self.ScanDelay


def _due(record, now):
    """Return whether the outbox should send record now.

    A failed message retries automatically after each delay in RetryDelays,
    then waits for a manual Retry, which sets it back to pending.
    """
    if record.status == 'pending':
        return record.attempts <= len(SendIpexDoer.RetryDelays)
    return (record.status == 'failed' and record.attempts <= len(SendIpexDoer.RetryDelays)
            and record.retry_at <= now)


class PresentIpexDoer(credentialing.CredentialUpdateDoer):
    """Bind one immutable Grant in its locally controlled presentation registries.

    Retain the binding before waiting for receipts so the same Grant can resume
    without advancing its presentation registry a second time.
    """

    def __init__(self, vault, hab, parsed, registries, codes=None, **kwa):
        self.vault, self.hab, self.parsed = vault, hab, parsed
        self.serder, self.registries = parsed.serder, registries
        self.estates = {controller.pre: controller.kever.lastEst.d
                        for controller in [hab, *(registry.hab for registry in registries.values())]}
        self.codes = {pre: list(values) for pre, values in (codes or {}).items()}
        self.error = ''
        super().__init__(doers=[doing.doify(self.presentDo)], **kwa)

    def recur(self, tyme, deeds=None):
        try:
            return super().recur(tyme, deeds)
        except Exception as ex:
            self.error = str(ex)
            self.vault.signals.emit_doer_event('Ipex', 'preparation_failed',
                                               {'said': self.serder.said, 'error': self.error})
            return True

    def presentDo(self, tymth=None, tock=0.0, **kwa):
        self.wind(tymth)
        yield self.tock
        receiptor = None
        try:
            _require_vault(self.vault, self.hab)
            if any((controller := self.vault.hby.habByPre(pre)) is None or controller.kever.lastEst.d != said
                   for pre, said in self.estates.items()):
                raise ValueError('Identifier key state changed. Review the presentation and witness authentication again.')
            _require_route(self.vault, self.hab, self.serder.sad['ri'])
            registrar = Registrar(rgy=self.vault.rgy)
            receiptor = LocksmithReceiptor(hby=self.vault.hby)
            self.extend([receiptor])
            auths = {}
            for pre, values in self.codes.items():
                auths[pre] = {}
                for entry in values:
                    wit, code = entry.split(':', 1)
                    auths[pre][wit] = f'{code}#{helping.nowIso8601()}'
            self.codes.clear()
            proofs = {}
            self.vault.signals.emit_doer_event('Ipex', 'preparing', {'said': self.serder.said})
            for regk, registry in self.registries.items():
                inception = self.vault.rgy.store.event(regk)
                yield from self.anchor(registry, inception, receiptor, auths.get(registry.hab.pre, {}))
                key = self.serder.said, regk
                if saved := self.vault.db.presentations.get(key):
                    update = self.vault.rgy.store.event(saved.update)
                    blinder = Blinder(clan=BlindState, qb64=saved.blinder)
                    if (not update or update.regid != regk or registry.head.qb64 not in (update.said, update.sad['p'])
                            or regeventing.vetBlind(blinder, blid=update.sad['b']) != (self.serder.said, 'presented')):
                        raise kering.ValidationError('The saved presentation binding has changed.')
                else:
                    blinder, update = registrar.present(registry, grant=self.serder)
                    self.vault.db.presentations.pin(key, PresentationProof(blinder.qb64, update.said))
                yield from self.anchor(registry, update, receiptor, auths.get(registry.hab.pre, {}))
                sn, _ = credentialing.regeventing.vetAnchor(update, db=self.vault.hby.db,
                                                          issuer=registry.hab.pre)
                anchor = SerderKERI(raw=registry.hab.msgOwnEvent(sn=sn))
                proofs[regk] = blinder.data, SealEvent(i=registry.hab.pre, s=anchor.snh, d=anchor.said)
            yield from self.publish(list(self.registries.values()))
            for nest in self.parsed.nests:
                for _, regk in ipexing.IpexHandler._presentationRegistries(nest.serder) or []:
                    if regk in proofs:
                        proof, source = proofs[regk]
                        nest.bsqs.append(proof)
                        nest.ssts.append(source)
            prior = self.vault.hby.db.exns.get((self.serder.sad.get('p', ''),)) if self.serder.sad.get('p', '') else None
            if error := exchange_error(self.vault, prior):
                raise kering.ValidationError(error)
            stream = exchanging.serializeParsedSubstream(self.parsed)
            self.vault.mbx.parser.parse(ims=bytearray(stream), local=True, version=kering.Vrsn_2_0)
            if not self.vault.exc.complete(self.serder.said):
                raise kering.ValidationError('Outgoing IPEX has not passed protocol verification')
            submit(self.vault, self.hab, self.serder, b'')
        except (OSError, kering.KeriError, ValueError) as ex:
            self.error = str(ex)
            if self.vault.db.opened:
                self.vault.signals.emit_doer_event('Ipex', 'preparation_failed',
                                                   {'said': self.serder.said, 'error': self.error})
            logger.exception('Presentation preparation failed')
        finally:
            if receiptor is not None:
                self.remove([receiptor])


class SendIpexDoer(credentialing.CredentialUpdateDoer):
    """Receipt a retained native exchange and submit authorized delivery."""

    Timeout = 30.0

    RetryDelays = (30.0, 60.0, 120.0)

    def __init__(self, vault, said, **kwa):
        self.vault, self.said = vault, said
        super().__init__(doers=[doing.doify(self.sendDo)], **kwa)

    def sendDo(self, tymth=None, tock=0.0, **kwa):
        self.wind(tymth)
        yield self.tock
        delivery = None
        receiptor = None
        record = None
        consent = None
        claimed = False
        try:
            _require_vault(self.vault)
            record = self.vault.db.outbox.get((self.said,))
            if record is not None and not _due(record, helping.nowUTC().timestamp()):
                record = None  # Local acceptance can still need witness receipts.
            self.serder = self.vault.hby.db.exns.get((self.said,))
            if self.serder is None:
                raise kering.ValidationError('Saved submission has no retained message')
            self.hab = self.vault.hby.habByPre(self.serder.pre)
            if self.hab is None:
                raise kering.ValidationError('Saved submission has no local sender')
            if self.serder.route == '/ipex/admit':
                consent = self.vault.db.receipts.get((self.hab.pre, self.serder.sad.get('p', '')))
            preparing = consent is not None and consent.status == 'preparing'
            if record is None and not preparing:
                return
            # Finish an already signed acceptance even when its Admit cannot travel.
            wire_error = exchange_error(self.vault, self.serder, sending=True) if record else None
            if wire_error and not preparing:
                raise kering.ValidationError(wire_error)
            disclosure = self.serder.route == '/ipex/grant' and self.serder.sad['a'].get('o')
            if record is not None and not wire_error:
                if disclosure:
                    _validate_outgoing_grant(self.vault, self.hab, self.serder)
                if consent is not None and not consent.send:
                    raise kering.ValidationError('Network delivery was not authorized')
                _require_route(self.vault, self.hab, self.serder.sad['ri'],
                               reply=self.serder.route not in ('/ipex/admit', '/ipex/spurn'))
                record.status, record.error = 'sending', ''
                record.missing_route = False
                record.attempts += 1
                claimed = True
                self.vault.db.outbox.pin((self.said,), record)
            # The EXN and its exact source seals are durable before this wait.
            anchors = _pending_anchors(self.vault, self.serder)
            if anchors:
                receiptor = LocksmithReceiptor(hby=self.vault.hby)
                self.extend([receiptor])
                self.vault.signals.emit_doer_event('Ipex', 'awaiting_witnesses', {'said': self.said})
                for hab, anchor in anchors:
                    yield from self.receipt(hab, anchor, receiptor, {})
                if disclosure:
                    _validate_outgoing_grant(self.vault, self.hab, self.serder)
            if consent is not None:
                accepted = consent.status == 'accepted'
                _finish_receipt(self.vault, self.hab.pre, self.serder.sad.get('p', ''), consent)
                if consent.status != 'accepted':
                    raise kering.MissingChainError('Witness receipts are still pending for the IPEX anchor')
                if not accepted:
                    self.vault.signals.emit_doer_event('Ipex', 'accepted', {'said': self.said})
            if record is None:
                return
            if error := exchange_error(self.vault, self.serder, sending=True):
                raise kering.ValidationError(error)
            if self.serder.route == '/ipex/agree':
                _copy_offer(self.vault, self.vault.hby.db.exns.get((self.serder.sad['p'],)))
            elif self.serder.route == '/ipex/offer':
                assignment = self.vault.db.copy_authorizations.get((self.hab.pre, self.serder.sad['ri']))
                if assignment and assignment.offer == self.said:
                    _active_authorization(self.vault, assignment.authorization, self.hab)
            # Receipts may take several scheduler turns. Endpoint authority can
            # change during that wait; StreamPoster must never fall back to witnesses.
            role, endpoints = _require_route(self.vault, self.hab, self.serder.sad['ri'],
                                             reply=self.serder.route not in ('/ipex/admit', '/ipex/spurn'))
            self.vault.signals.emit_doer_event('Ipex', 'sending', {'said': self.said})
            poster = forwarding.StreamPoster(hby=self.vault.hby, hab=self.hab,
                                             recp=self.serder.sad['ri'], topic='credential')
            prefixes = []
            if self.serder.route == '/ipex/grant':
                for nest in exchanging.loadParsedNestedSubstreams(self.vault.hby, self.serder.said):
                    prefixes.append(nest.serder.israid)
                    issuee = nest.serder.iseaid
                    # Issuer authentication does not require the subject's KEL.
                    if (issuee is not None and issuee != self.serder.sad['ri']
                            and issuee in self.vault.hby.kevers):
                        prefixes.append(issuee)
            from locksmith.core.remoting import identifier_introduction
            stream = bytearray().join(self.vault.hby.db.cloneDelegation(self.hab.kever, gvrsn=kering.Vrsn_2_0))
            stream.extend(identifier_introduction(self.hab, vault=self.vault))
            authorization = None
            if disclosure and self.vault.db.bulk.get((self.serder.sad['a']['o'][0],)):
                authorization = grant_credential(self.vault, self.said)
                for aid in authorization.sad['a']['aids']:
                    holder = self.vault.hby.habByPre(aid)
                    if not holder or not receiving_ready(self.vault, holder):
                        raise kering.ConfigurationError('Set up a return route for each authorized identifier.')
                    stream.extend(identifier_introduction(holder, vault=self.vault))
            for pre in dict.fromkeys(prefixes):
                if pre == self.hab.pre:
                    continue  # Its complete introduction was already sent above.
                stream.extend(self.hab.replay(pre=pre, gvrsn=kering.Vrsn_2_0))
            if self.serder.route == '/ipex/admit':
                keys = self.vault.db.grant_keys.get((self.serder.sad['p'],))
                if keys and self.serder.sad.get('x') == self.serder.sad['p']:
                    stream.extend(keys.stream.encode())
            stream.extend(exchanging.serializeMessage(self.vault.hby, self.said))
            if authorization:
                stream.extend(sedi.authorization_query(self.vault, self.serder, authorization.regid))
            if role == kering.Roles.mailbox:
                # The mailbox requires a signed /fwd envelope for each message.
                frames = bytearray(stream)
                parser = parsing.Parser(version=kering.Vrsn_2_0)
                # The operator needs the signer's key history to verify the envelopes.
                forwarded = self.hab.replay(gvrsn=kering.Vrsn_2_0)
                offset = 0
                while frames:
                    serder = parser.parseOneBare(ims=frames, processive=False).serder
                    end = len(stream) - len(frames)
                    envelope, atc = poster.createForward(self.hab, endpoints, serder,
                                                         stream[offset + serder.size:end], poster.topic)
                    forwarded.extend(envelope.raw)
                    forwarded.extend(atc)
                    offset = end
                mailbox = random.choice(list(endpoints))
                endpoints = {mailbox: endpoints[mailbox]}
                stream = forwarded
            doers = poster.sendDirect(self.hab, endpoints, msg=stream)
            if not doers:
                raise kering.ConfigurationError('No transport could submit this IPEX message')
            # Own recurrence here so child transport failures reach this retry
            # boundary rather than escaping through the vault scheduler.
            delivery = doing.DoDoer(doers=doers, tymth=self.tymth)
            delivery.enter()
            deadline = self.tyme + self.Timeout
            while not delivery.recur(tyme=self.tyme):
                if self.tyme >= deadline:
                    raise TimeoutError('IPEX transport did not finish before its deadline')
                yield self.tock
            for messenger in poster.messagers:
                if isinstance(messenger, agenting.HTTPStreamMessenger):
                    if messenger.rep is None or not 200 <= messenger.rep.status < 300:
                        status = messenger.rep.status if messenger.rep is not None else 'no response'
                        if status == 'no response' or status in (408, 429) or status >= 500:
                            raise OSError(f'IPEX transport request failed ({status})')
                        raise kering.ValidationError(f'IPEX transport request failed ({status})')
            record.status = 'submitted'
            self.vault.db.outbox.pin((self.said,), record)
            self.vault.signals.emit_doer_event('Ipex', 'transport_submitted', {'said': self.said})
        except credentialing.RegistryCheckPending:
            # A reopened vault must refresh evidence before it can send. The outbox
            # will revisit this message without spending a transport attempt.
            if claimed:
                record.attempts -= 1
        except (OSError, httping.HTTPException, kering.KeriError, ValueError) as ex:
            if record is not None and self.vault.db.opened:
                failure = ('blocked' if isinstance(ex, (kering.ValidationError, kering.ConfigurationError))
                           else 'failed')
                record.status, record.error = failure, str(ex)
                record.missing_route = isinstance(ex, MissingRouteError)
                delays = self.RetryDelays
                record.retry_at = (helping.nowUTC().timestamp()
                                   + delays[min(max(record.attempts, 1), len(delays)) - 1])
                self.vault.db.outbox.pin((self.said,), record)
                self.vault.signals.emit_doer_event('Ipex', 'send_failed',
                                                   {'said': self.said, 'error': record.error})
            elif consent is not None and self.vault.db.opened:
                consent.status, consent.error = 'interrupted', str(ex)
                self.vault.db.receipts.pin((self.hab.pre, self.serder.sad.get('p', '')), consent)
                self.vault.signals.emit_doer_event('Ipex', 'preparation_failed',
                                                   {'said': self.said, 'error': str(ex)})
            logger.exception('IPEX submission failed')
        finally:
            if receiptor is not None:
                self.remove([receiptor])
            if delivery is not None:
                delivery.exit()
            if claimed and record.status == 'sending' and self.vault.db.opened:
                record.status = 'pending' if record.attempts <= len(self.RetryDelays) else 'failed'
                self.vault.db.outbox.pin((self.said,), record)
