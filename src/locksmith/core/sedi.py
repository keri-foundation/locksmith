"""SEDI authorization, Core copies and delegation evidence."""
from collections.abc import Mapping
from dataclasses import dataclass
from functools import partial

import pysodium
from keri import kering
from keri.acdc import acdcmap, auxing, chaining, evaluating
from keri.core import Blinder, Compactor, Encrypter, Mapper, Noncer, Prefixer, Saider, Salter, SerderKERI, Signer
from keri.help import helping
from keri.peer import exchanging

from locksmith.db.basing import GrantKeys


BULK_AUTH = 'EFcC48RyJKClqRrjRaIX3kiBTcmQOM0e2JiFoxv2EuJ2'
# The SEDI guide names these sources. Its Bespoke schema leaves their types open.
BESPOKE = 'EGcqmkrnaQz8F1PEekLOaySiW-uDaJ0SfoqtSuqCvEif'
BESPOKE_SOURCES = {
    'core': 'EN0JtdzBmFuTUzyJG9CXZhtdu-bW0V6L95bsVBzi-cY-',
    'residence': 'EH5hn7CbtDFxhS3IKioC8P-e4YyZoxqzhRpr4X_e32BD',
    'age': 'EPqXrwPT6b0_KghrrMuIdmuD68Aytv1XK6jU86EumgJV',
    'image': 'EKuGAkHNpj5ujsEWQuZFe8bbuSrIOwojUNjgirDtWIAb',
    'guardian': 'EDJzXg34opr6-odFix6lpiccfHF7ksITHuIES_MQRH4b',
    'social': 'EB8MUTKRg8284YPduyhDgUVvNM192-247KcRaXhIxoni',
}


DELEGATION_SCHEMAS = {
    'EBbOpBe0lP_epHhakeiXdOmeal3leDfLRf0PAItsanoQ',  # Organizational Unit
    'EGx4BLclkjhaK1501guyBifxuTTJLwuK61InBTdkKF7v',  # Issuing Agent
    BESPOKE_SOURCES['guardian'],
}


def primary_holder(vault, view):
    """Return the local subject of an accepted primary Core from an external issuer."""
    sad = view['sad']
    attrs = sad.get('a')
    if (is_core(sad) and isinstance(attrs, Mapping)
            and attrs.get('primary') is True and view['status']['et'] == 'issued'
            and sad.get('rd') and view['accepted_at'] and view['held'] and sad['i'] not in vault.hby.prefixes
            and view['subject'] == view['recipient']):
        return view['subject']
    return None


def copy_aids(vault):
    """Keep reserved and retired copy identifiers out of ordinary wallet choices."""
    return {aid for _, batch in vault.db.bulk.getTopItemIter() for aid in batch.aids}


def copy_recipients(vault, aids):
    """An outgoing offer already reveals its signer, even if delivery is still pending."""
    peers = {aid: set() for aid in aids}
    if peers:
        for keys, _ in vault.db.outbox.getTopItemIter():
            message = vault.hby.db.exns.get(keys)
            if message and message.pre in peers and message.route in ('/ipex/offer', '/ipex/grant'):
                peers[message.pre].add(message.sad['ri'])
    return peers


@dataclass(frozen=True)
class CoreCopy:
    number: int
    said: str
    aid: str
    active: bool
    recipients: set[str]


def copy_groups(vault, views):
    """Match held copies to the exact subject and registry recorded at acceptance."""
    held = {(v['subject'], v['sad'].get('rd')): v for v in views if v['held'] and is_copy(v['sad'])}
    peers = copy_recipients(vault, (aid for aid, _ in held))
    groups = {}
    for _, batch in vault.db.bulk.getTopItemIter():
        for number, aid in enumerate(batch.aids, batch.index + 1):
            if view := held.get((aid, batch.registries.get(aid))):
                copy = CoreCopy(number, view['sad']['d'], aid, view['status']['et'] == 'issued', peers[aid])
                groups.setdefault(batch.primary, []).append(copy)
    for copies in groups.values():
        copies.sort(key=lambda copy: copy.number)
    return groups


def available_aids(app, holder):
    """Use the same individual signing identities as the exchange dialog."""
    from locksmith.core.habbing import list_eligible_local_identifiers

    return [aid for local in list_eligible_local_identifiers(app)
            if (aid := local['prefix']) != holder
            and app.vault.hby.habByPre(aid).kever.prefixer.transferable]


def next_index(vault, primary):
    return max((batch.index + len(batch.aids) for _, batch in vault.db.bulk.getTopItemIter()
                if batch.primary == primary), default=0)


def check_authorization(auth):
    """Check the ordered assignment, its validity window and optional registry list."""
    try:
        attrs = auth.sad['a']
        aids, index = attrs['aids'], attrs['index']
        if (schema_id(auth) != BULK_AUTH or not auth.regid
                or not isinstance(aids, list) or not aids or len(set(aids)) != len(aids)
                or auth.israid in aids or auth.iseaid in aids):
            raise ValueError
        for aid in aids:
            prefix = Prefixer(qb64=aid)
            if prefix.qb64 != aid or not prefix.transferable:
                raise ValueError
        if 'prds' in attrs:
            prds = attrs['prds']
            if (not isinstance(prds, list) or len(prds) != len(aids) or len(set(prds)) != len(prds)
                    or auth.regid in prds or any(Saider(qb64=r).qb64 != r for r in prds)):
                raise ValueError
        if (isinstance(index, str) and not index.startswith('-') and format(int(index, 16), 'x') == index
                and helping.fromIso8601(attrs['issued']) <= helping.nowUTC() < helping.fromIso8601(attrs['expires'])):
            return
    except (AttributeError, KeyError, TypeError, ValueError, kering.KeriError):
        pass
    raise kering.ValidationError('The bulk issuance authorization is invalid or expired.')


def is_core(sad):
    schema = sad.get('s')
    return (schema.get('$id') if isinstance(schema, Mapping) else schema) == BESPOKE_SOURCES['core']


def is_copy(sad):
    return is_core(sad) and isinstance(sad.get('a'), Mapping) and sad['a'].get('primary') is False


CORE_FIELDS = ('givenName', 'middleName', 'familyName', 'nameSuffix', 'birthDate',
               'facialImageProof', 'legalPresenceStatus', 'issuedDate', 'expirationDate')


def bulk_salt(vault, authorization):
    """Recover the authorization secret on either side of the admitted exchange."""
    batch = vault.db.bulk.get((authorization,))
    if batch:
        admit = vault.hby.db.exns.get((batch.admit,))
        grant = admit.sad['p'] if admit else None
    else:
        accepted = vault.db.accepted.get((authorization,))
        grant = accepted.grant if accepted else None
    keys = vault.db.grant_keys.get((grant,)) if grant else None
    if not keys or not keys.salt:
        raise kering.MissingChainError('Waiting for the authorization key exchange.')
    return _secret(vault.hby, keys.salt, Salter)


def registry_salt(salter, index, regid):
    path = f'BulkRegistrySalt.{index:x}.{regid}'
    return Noncer(raw=salter.stretch(size=16, path=path, slow=False)).qb64


def core_template(primary):
    """Require the full fixed content before admitting an authorization."""
    try:
        values = {name: primary['a'][name]['value'] for name in CORE_FIELDS}
        agent = primary['e']['utahAgent']
        return values, {key: agent[key] for key in ('n', 's', 'o')}, primary['r']['l']
    except (KeyError, TypeError) as ex:
        raise kering.ValidationError('Fully disclose the primary Core SEDI.') from ex


def core_copy(primary, salter, index, aid, regid, presentation=None):
    """Rebuild the canonical Core in schema order, independent of the primary's UUIDs."""
    def nonce(suffix):
        return Noncer(raw=salter.stretch(size=16, path=f'{index:x}{suffix}', slow=False)).qb64

    values, agent, text = core_template(primary)
    attrs = dict(d='', u=nonce('/0'), i=aid)
    if presentation:
        attrs['rd'] = presentation
    attrs['primary'] = False
    for slot, (field, value) in enumerate(values.items()):
        attrs[field] = dict(d='', u=nonce(f'/0/{slot:x}'), value=value)
    edge = dict(d='', u=nonce('/1'), utahAgent=dict(d='', u=nonce('/1/0'), **agent))
    rules = dict(d='', l=text)

    def expand(block, fields):
        compactor = Compactor(mad=block, makify=True, compactify=True, saidive=True, kind=kering.Kinds.json)
        return compactor.partials[tuple('.' + field for field in fields)].mad

    return acdcmap(israid=primary['i'], uuid=nonce(''), regid=regid, schema=BESPOKE_SOURCES['core'],
                   attribute=expand(attrs, CORE_FIELDS), edge=expand(edge, ('utahAgent',)),
                   rule=Mapper(mad=rules, makify=True, saidive=True, kind=kering.Kinds.json).mad,
                   kind=kering.Kinds.json)


def _protect(hby, secret):
    encrypter = hby.mgr.encrypter
    return encrypter.encrypt(prim=secret).qb64 if encrypter else secret.qb64


def _secret(hby, value, klas):
    decrypter = hby.mgr.decrypter
    return decrypter.decrypt(qb64=value, klas=klas) if decrypter else klas(qb64=value)


def _shared_salt(hby, peer, private):
    # Match the X25519 agreement in KERIpy's SEDI example. Each authorization
    # has its own ephemeral pair, independent of the wallet signing keys.
    shared = pysodium.crypto_box_beforenm(Encrypter(qb64=peer).raw, private)
    return _protect(hby, Salter(raw=shared[:16]))


def authorization_query(vault, grant, registry):
    """Retain the query and its ephemeral seed until the authenticated reply."""
    keys = vault.db.grant_keys.get((grant.said,))
    if keys and keys.salt:
        return b''
    seed = _secret(vault.hby, keys.seed, Signer) if keys else Signer()
    public, _ = pysodium.crypto_box_seed_keypair(seed.raw)
    query, atc = auxing.dhkeQuery(vault.hby.habByPre(grant.pre), grant, {registry: Encrypter(raw=public)},
                                 dt=SerderKERI(raw=keys.stream.encode()).stamp if keys else None)
    if not keys:
        keys = GrantKeys(registry, (query.raw + atc).decode(), seed=_protect(vault.hby, seed))
        vault.db.grant_keys.put((grant.said,), keys)
    return keys.stream.encode()


def answer_query(vault, grant, registry):
    """Answer the authenticated query once, including after a restart."""
    saved = vault.db.grant_keys.get((grant.said,))
    if saved and saved.salt:
        return
    if not saved or saved.registry != registry:
        raise kering.MissingChainError('Waiting for the issuer key exchange.')
    query = SerderKERI(raw=saved.stream.encode())
    public, private = pysodium.crypto_box_keypair()
    reply, atc = auxing.dhkeReply(vault.hby.habByPre(grant.sad['ri']), grant, query,
                                 {registry: Encrypter(raw=public)})
    salt = _shared_salt(vault.hby, query.sad['q']['pk'][registry], private)
    keys = GrantKeys(registry, (reply.raw + atc).decode(), salt=salt)
    vault.db.grant_keys.pin((grant.said,), keys)


def _origin(nests):
    return nests[0]['serder'] if isinstance(nests[0], Mapping) else nests[0].serder


def copy_openings(vault, grant):
    """Open a matched issuance through any vacuous updates to the last binding."""
    origins = grant.sad['a'].get('o')
    if grant.route != '/ipex/grant' or not grant.sad.get('x') or not origins or len(origins) != 1:
        return []
    aid = grant.sad['ri']
    agree = vault.hby.db.exns.get((grant.sad['p'],))
    if not agree or agree.route != '/ipex/agree' or agree.pre != aid:
        return []
    if grant.pre in vault.hby.prefixes:
        assignment = vault.db.copy_authorizations.get((grant.pre, aid))
        if not assignment or assignment.offer != agree.sad['p']:
            return []
        said, index, regid = assignment.authorization, assignment.index, assignment.registry
    else:
        for (said,), batch in vault.db.bulk.getTopItemIter():
            if aid in batch.aids:
                break
        else:
            return []
        position = batch.aids.index(aid)
        index = batch.index + position
        if aid in batch.registries:
            accepted = vault.db.accepted.get((origins[0],))
            if not accepted or accepted.grant != grant.said:
                return []
            regid = batch.registries[aid]
        elif (batch.active and (item := batch.pending.get(aid))
              and item.request == grant.sad['x'] and item.offer == agree.sad['p']):
            regid = item.registry
        else:
            return []

    return registry_openings(vault, said, index, regid, origins[0])


def registry_openings(vault, authorization, index, regid, credential):
    """Open the current binding and any newer vacuous updates for either wallet."""
    store = vault.rgy.store
    head = store.headEvent(regid)
    if not head or not head.sn:
        return []
    salt = registry_salt(bulk_salt(vault, authorization), index, regid)
    proofs = []
    for sn in range(head.sn, 0, -1):
        event = store.seqEvent(regid, sn)
        if not event:
            return []
        proof = Blinder.unblind(event.sad['b'], sn=sn, salt=salt, acdc=credential,
                                states=['issued', 'revoked'], slow=False)
        if not proof:
            return []
        proofs.append(proof)
        if proof.state:
            return proofs if proof.crew.td == credential else []
    return []


class AuxiliaryHandler(auxing.AuxiliaryHandler):
    """Bind native key exchanges to retained wallet decisions."""

    def __init__(self, vault):
        super().__init__(vault.hby)
        self.vault = vault

    def issuerBlinders(self, grant, *, extra=(), store=None):
        proofs = copy_openings(self.vault, grant)
        return super().issuerBlinders(grant, extra=(*extra, *proofs), store=store)

    def processReply(self, *, serder, route, **kwa):
        if route == auxing.DHKE_ROUTE and isinstance(serder.sad.get('a'), Mapping):
            xid = serder.sad['a'].get('x')
            if isinstance(xid, str) and xid and (xid, route) not in self.requests:
                # KERIpy correlates live queries in memory. Restore our signed
                # authorization query before it authenticates a delayed reply.
                keys = self.vault.db.grant_keys.get((xid,))
                if keys and keys.seed:
                    authorization_query(self.vault, self.hby.db.exns.get((xid,)), keys.registry)
        result = super().processReply(serder=serder, route=route, **kwa)
        if route == auxing.DHKE_ROUTE:
            xid = serder.sad['a']['x']
            keys = self.vault.db.grant_keys.get((xid,))
            if keys and keys.seed:
                seed = _secret(self.hby, keys.seed, Signer)
                _, private = pysodium.crypto_box_seed_keypair(seed.raw)
                keys.salt = _shared_salt(self.hby, result[keys.registry], private)
                keys.seed = ''
                self.vault.db.grant_keys.pin((xid,), keys)
        return result

    def processQuery(self, *, serder, route, **kwa):
        if route != auxing.DHKE_ROUTE:
            return super().processQuery(serder=serder, route=route, **kwa)
        payload = serder.sad.get('q')
        xid = payload.get('x') if isinstance(payload, Mapping) else None
        # A query references the opening Apply, but proof escrow is keyed by Grant.
        # After a restart, wait for native verification to restore the live Grant.
        if isinstance(xid, str) and xid:
            for (said,), grant in self.hby.db.epse.getTopItemIter():
                if (grant.sad.get('x') or said) == xid and said not in self.grants:
                    self.vault.mbx.defer_frame = True
                    return
        result = super().processQuery(serder=serder, route=route, **kwa)
        grant = self._grantForXid(xid)
        if grant.said == xid:
            # The issuer can close its wallet before consenting to the authorization.
            pending = self.grants.get(xid)
            nests = pending.nests if pending else exchanging.loadParsedNestedSubstreams(self.hby, xid)
            origin = _origin(nests)
            if schema_id(origin) == BULK_AUTH:
                self.vault.db.grant_keys.put((xid,), GrantKeys(origin.regid, serder.raw.decode()))
        return result


def schema_id(credential):
    schema = credential.schema
    return schema.get('$id') if isinstance(schema, Mapping) else schema


def _all_verified(reducer, members):
    # One valid OR member can authorize a Grant. It cannot verify its siblings.
    for member in members:
        if member.verdict != chaining.Verdicts.valid:
            return member
    return reducer(members)


class _DelegationReview(evaluating.EdgeEvaluator):
    """Collect delegation credentials in upstream-to-downstream order."""

    def __init__(self, evaluator):
        super().__init__(evaluator.schemaEvaluator, evaluator.verifyNode, evaluator.isDelegated,
                         reducers={op: partial(_all_verified, reducer) for op, reducer in evaluator.reducers.items()})
        self.sources = {}

    def _evaluateLeafEdge(self, group, *, nodes, **kwa):
        verdict = super()._evaluateLeafEdge(group, nodes=nodes, **kwa)
        if verdict is None or verdict.verdict != chaining.Verdicts.valid:
            return verdict
        far = nodes[group['n']].serder
        if schema_id(far) not in DELEGATION_SCHEMAS:
            return verdict
        operators = group.get('o') or []
        operators = [operators] if isinstance(operators, str) else operators
        delegative = next((op for op in reversed(operators) if op in evaluating.DelegativeEdgeOps), None)
        if delegative in ('I2I', 'DI2I') or (far.iseaid and not any(
                op in evaluating.DefaultSuppressingEdgeOps for op in operators)):
            self.sources[far.said] = far
        return verdict


def grant_delegations(vault, origin, nests):
    """Return verified delegation sources, or None when the evidence is incomplete."""
    nodes = {nest.serder.said: nest for nest in nests}
    if origin not in nodes:
        return None
    if not nodes[origin].serder.sad.get('e') or not any(
            schema_id(nest.serder) in DELEGATION_SCHEMAS for nest in nests):
        return []
    for nest in nests:
        # Native signature verification uses the in-memory key state cache.
        try:
            vault.hby.db.kevers[nest.serder.israid]
        except KeyError:
            pass
    review = _DelegationReview(vault.exc.routes['/ipex/grant'].edgeEvaluator)
    records = {}
    verdict = review.evaluate(origin, nodes=nodes, records=records)
    if (verdict is None or verdict.verdict != chaining.Verdicts.valid
            or any(record.state != 'issued' for record in records.values())):
        return None
    return list(review.sources.values())
