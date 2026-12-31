import importlib
import logging
import ssl
from time import monotonic, sleep
from types import SimpleNamespace

import pytest
from hio.base import doing
from keri import kering
from keri.app import habbing
from keri.core import Codens, Counter, SerderKERI, coring, eventing, parsing
from keri.db import dbing
from keri.acdc import registraring

from locksmith.core.messaging import delivery_route
from locksmith.core.remoting import message_version
from locksmith.core.ipexing import prepare
from locksmith.db.basing import (
    BrowserPluginSettings,
    IdentifierMetaInfo,
    LocksmithBaser,
    OTPSecret,
    OTPSecrets,
)
from locksmith.plugins.kerifoundation.db.basing import (
    ACCOUNT_STATUS_ONBOARDED,
    KFBaser,
    KFAccountRecord,
    ProvisionedWitnessRecord,
    WitnessRecord,
)


@pytest.mark.parametrize(
    "module_name",
    [
        "locksmith.core.adjudication",
        "locksmith.core.configing",
        "locksmith.core.credentialing",
        "locksmith.core.grouping",
        "locksmith.core.habbing",
        "locksmith.core.indirecting",
        "locksmith.core.ipexing",
        "locksmith.core.remoting",
        "locksmith.core.vaulting",
        "locksmith.plugins.kerifoundation.onboarding.service",
        "locksmith.plugins.kerifoundation.plugin",
        "locksmith.plugins.kerifoundation.witnesses.list",
        "locksmith.plugins.kerifoundation.witnesses.provision",
        "locksmith.turret.directing",
        "locksmith.ui.vault.credentials.issued.list",
        "locksmith.ui.vault.identifiers.accept_delegate",
        "locksmith.ui.vault.identifiers.create",
        "locksmith.ui.vault.identifiers.list",
        "locksmith.ui.vault.notifications.list",
        "locksmith.ui.vault.remotes.view",
    ],
)
def test_keri_v2_migration_import_surfaces(module_name):
    importlib.import_module(module_name)


def test_locksmith_custom_komer_stores_round_trip_and_iterate(tmp_path):
    otp_db = OTPSecrets(name="otp-secrets-v2", headDirPath=str(tmp_path), reopen=True)
    try:
        otp_db.otpSecrets.pin(
            keys=("vault-a",),
            val=OTPSecret(vault="vault-a", secret="SECRET"),
        )
        assert otp_db.otpSecrets.get(keys=("vault-a",)).secret == "SECRET"
    finally:
        otp_db.close()

    reopened_otp_db = OTPSecrets(name="otp-secrets-v2", headDirPath=str(tmp_path), reopen=True)
    try:
        assert reopened_otp_db.otpSecrets.get(keys=("vault-a",)).vault == "vault-a"
    finally:
        reopened_otp_db.close()

    db = LocksmithBaser(name="locksmith-v2", headDirPath=str(tmp_path), reopen=True)
    try:
        db.idm.pin(
            keys=("AID_1",),
            val=IdentifierMetaInfo(prefix="AID_1", auth_pending=True),
        )
        db.pluginSettings.pin(
            keys=("browser",),
            val=BrowserPluginSettings(
                locksmith_identifier="AID_1",
                locksmith_alias="aid-one",
                plugin_identifier="PLUGIN_1",
            ),
        )

        assert db.idm.get(keys=("AID_1",)).auth_pending is True
        assert db.pluginSettings.get(keys=("browser",)).plugin_identifier == "PLUGIN_1"
    finally:
        db.close()


def test_kf_custom_komer_stores_round_trip_and_iterate(tmp_path):
    db = KFBaser(name="kf-v2", headDirPath=str(tmp_path), reopen=True)
    try:
        account = KFAccountRecord(
            account_aid="AID_ACCOUNT",
            account_alias="account",
            status=ACCOUNT_STATUS_ONBOARDED,
        )
        witness = WitnessRecord(
            eid="WIT_1",
            url="https://wit.example",
            oobi="https://wit.example/oobi/WIT_1/controller",
            hab_pre="AID_ACCOUNT",
        )
        provisioned = ProvisionedWitnessRecord(
            boot_url="https://boot.example",
            witness_url="https://wit.example",
            eid="WIT_1",
            oobi="https://wit.example/oobi/WIT_1/controller",
            hab_pre="AID_ACCOUNT",
        )

        db.pin_account(account)
        db.attach_identifier("AID_ACCOUNT")
        db.witnesses.pin(keys=("AID_ACCOUNT", "WIT_1"), val=witness)
        db.provisionedWitnesses.pin(keys=("AID_ACCOUNT", "https://boot.example"), val=provisioned)

        assert db.get_account() == account
        assert db.list_attached_identifier_prefixes() == ["AID_ACCOUNT"]
        assert list(db.witnesses.getTopItemIter(keys=("AID_ACCOUNT",))) == [
            (("AID_ACCOUNT", "WIT_1"), witness)
        ]
        provisioned_rows = list(db.provisionedWitnesses.getTopItemIter(keys=("AID_ACCOUNT",)))
        assert [row for _, row in provisioned_rows] == [provisioned]
    finally:
        db.close()


def test_message_version_detects_existing_keri10_event():
    with habbing.openHab(
        name="v1-sender",
        temp=True,
        version=kering.Vrsn_1_0,
        kind=kering.Kinds.json,
    ) as (_hby, hab):
        msg = bytes(hab.msgOwnEvent(sn=0))

    assert b"KERI10" in msg[:32]
    assert message_version(msg) == kering.Vrsn_1_0


def test_hab_replay_uses_v2_attachments_for_mixed_version_stream():
    with habbing.openHab(
        name="mixed-replay-sender",
        temp=True,
        version=kering.Vrsn_1_0,
        kind=kering.Kinds.json,
    ) as (_hby, hab):
        v1_stream = hab.replay(gvrsn=kering.Version)
        counter = Counter(
            qb64b=v1_stream[hab.kever.serder.size:],
            version=kering.Vrsn_2_0,
        )
        assert counter.name == Codens.AttachmentGroup

        hab.rotate(version=kering.Vrsn_2_0, kind=kering.Kinds.json)
        stream = hab.replay(gvrsn=kering.Version)

        with habbing.openHby(
            name="v2-replay-receiver",
            temp=True,
            version=kering.Vrsn_2_0,
        ) as hby:
            kvy = eventing.Kevery(db=hby.db, lax=True)
            parsing.Parser(kvy=kvy, local=False, version=kering.Vrsn_2_0).parse(
                ims=stream
            )

            assert not stream
            assert kvy.kevers[hab.pre].sn == 1
            assert kvy.kevers[hab.pre].serder.kind == kering.Kinds.json


def test_vault_constructs_with_real_keri_v2_stores(monkeypatch, tmp_path):
    from locksmith.core import vaulting

    class FakeTurretDoer(doing.DoDoer):
        def __init__(self, *args, **kwargs):
            super().__init__(doers=[])

    def locksmith_baser(name, base="", temp=False, reopen=True):
        return LocksmithBaser(
            name=f"{name}-locksmith",
            base=base,
            temp=temp,
            headDirPath=str(tmp_path),
            reopen=reopen,
        )

    monkeypatch.setattr(vaulting, "LocksmithBaser", locksmith_baser)
    monkeypatch.setattr(vaulting, "TurretDoer", FakeTurretDoer)

    with habbing.openHby(name="vault-v2", base="custom", temp=True) as hby:
        rgy = registraring.Regery(
            hby=hby,
            name=hby.name,
            base=hby.base,
            temp=hby.temp,
        )
        vault = None
        try:
            vault = vaulting.Vault(app=SimpleNamespace(), hby=hby, rgy=rgy)

            assert vault.hby is hby
            assert vault.db.base == hby.base
            assert vault.db.temp is hby.temp
            assert vault.rep.mbx.base == hby.base
            assert vault.rep.mbx.temp is hby.temp
            assert vault.notifier.noter.base == hby.base
            assert vault.notifier.noter.temp is hby.temp
            assert vault.counseling_completion_doers == {}
            assert vault.pluginSettings is None
            assert vault.turrent_doer is None
            assert vault.db.pluginSettings.get(keys=("default",)) is None
            assert hby.habByName(f"plugin-{hby.name}", ns="settings") is None

            assert vault.update_plugin_identifier("PLUGIN_AID") is None
            assert vault.db.pluginSettings.get(keys=("default",)) is None
            assert hby.habByName(f"plugin-{hby.name}", ns="settings") is None
        finally:
            if vault is not None:
                vault.db.close()
                vault.rep.mbx.close()
                vault.notifier.noter.close()
            rgy.close()


def test_keri_v2_runtime_object_api_surfaces():
    from keri.app import grouping

    with habbing.openHby(name="runtime-api-v2", temp=True) as hby:
        hab = hby.makeHab(name="runtime-aid")
        dgkey = dbing.dgKey(hab.pre, hab.kever.serder.said)

        assert hby.db.evts.get(keys=dgkey) is not None
        assert hby.db.wigs.get(keys=dgkey) == []

        number = coring.Number(sn=0, code=coring.NumDex.Huge)
        diger = coring.Diger(qb64=hab.kever.serder.said)
        hby.db.aess.pin(keys=dgkey, val=(number, diger))
        assert hby.db.aess.get(keys=dgkey)[0].sn == 0

        counselor = grouping.Counselor(hby=hby)
        assert callable(counselor.start)
        assert callable(counselor.complete)

        rgy = registraring.Regery(hby=hby, name=hby.name, temp=True)
        try:
            reg = rgy.makeRegistry(name='native', prefix=hab.pre)
            assert rgy.store.event(reg.regk).sad['t'] == 'rip'
        finally:
            rgy.close()


def test_add_identifier_flow_opens_dialog_with_keri_v2_salt(qapp):
    from PySide6.QtWidgets import QWidget

    from locksmith.ui.vault.identifiers.create import CreateIdentifierDialog
    from locksmith.ui.vault.identifiers.list import IdentifierListPage

    parent = QWidget()
    parent.app = SimpleNamespace(config=SimpleNamespace(), vault=None)

    page = IdentifierListPage(parent=parent)
    page._on_add_identifier()
    qapp.processEvents()

    dialogs = [
        widget
        for widget in qapp.topLevelWidgets()
        if isinstance(widget, CreateIdentifierDialog)
    ]

    assert dialogs
    assert len(dialogs[0].key_salt_field.text()) == 21


def test_locksmith_config_resalt_uses_keri_v2_salter():
    from keri.core.signing import Salter
    from locksmith.core.configing import LocksmithConfig

    config = LocksmithConfig()
    old_salt = config.salt
    try:
        salt = config.resalt()

        assert len(Salter(qb64=salt).raw) == 16
        assert config.salt == salt
    finally:
        config.salt = old_salt


def test_locksmith_receiptor_uses_keri_v2_httping(monkeypatch):
    from locksmith.core import receipting

    class FakeClient:
        def __init__(self):
            self.responses = ["one", "two"]
            self.responded = 0

        def respond(self):
            self.responses.pop(0)
            self.responded += 1

    client = FakeClient()
    captured = {}
    hab = SimpleNamespace()

    def replay(*, pre):
        captured.update(replay_pre=pre)
        return b"replayed-kel"

    hab.replay = replay
    hby = SimpleNamespace(prefixes={"AID"}, habs={"AID": hab})
    receiptor = receipting.LocksmithReceiptor(hby=hby)
    receiptor.tock = 0.0
    receiptor.extend = lambda doers: captured.update(extended=len(doers))
    receiptor.remove = lambda doers: captured.update(removed=len(doers))

    monkeypatch.setattr(
        receipting.agenting,
        "httpClient",
        lambda hab, wit: (client, object()),
    )

    def stream_cesr_requests(client, dest, ims, path=None, headers=None):
        captured.update(client=client, dest=dest, ims=bytes(ims))
        return 2

    monkeypatch.setattr(
        receipting.httping,
        "streamCESRRequests",
        stream_cesr_requests,
    )
    list(receiptor.catchup(pre="AID", wit="WIT"))

    assert captured == {
        "client": client,
        "dest": "WIT",
        "ims": b"replayed-kel",
        "extended": 1,
        "removed": 1,
        "replay_pre": "AID",
    }
    assert client.responded == 2


@pytest.mark.parametrize('timeout', [False, True])
def test_watcher_inquisitor_releases_transport_on_ack_or_timeout(monkeypatch, caplog, timeout):
    from locksmith.core import adjudication

    class FakeClient:
        responses = [SimpleNamespace(status=204, body=b"")]

        def respond(self):
            return self.responses.pop(0)

    class FakeHab:
        def query(self, target, *, src, route, query, **kwa):
            captured.update(target=target, src=src, route=route, query=query, **kwa)
            return b"qry"

    captured = {}
    client = FakeClient()
    client_doer = object()
    inq = adjudication.WatcherInquisitor.__new__(adjudication.WatcherInquisitor)
    inq.tock = 0.0
    inq.extend = lambda doers: captured.update(extended=doers)
    inq.remove = lambda doers: captured.update(removed=doers)

    monkeypatch.setattr(
        adjudication,
        "httpClient",
        lambda hab, wat: (client, client_doer),
    )
    monkeypatch.setattr(
        adjudication,
        "streamCESRRequests",
        lambda **kwa: captured.update(stream=kwa),
    )

    now = [0.]
    monkeypatch.setattr(adjudication, 'monotonic', lambda: now[0])
    with caplog.at_level(logging.INFO):
        request = inq.execute(lambda: now[0], hab=FakeHab(), pre="TARGET", wit="WATCHER",
                              route="ksn", query={"s": "0"})
        next(request)
        if timeout:
            client.responses.clear()
            next(request)
            now[0] += adjudication.NETWORK_TIMEOUT
        with pytest.raises(StopIteration):
            next(request)

    assert captured["stream"]["client"] is client
    assert captured["stream"]["dest"] == "WATCHER"
    assert captured["stream"]["ims"] == bytearray(b"qry")
    assert captured["version"] == kering.Vrsn_2_0
    assert captured["gvrsn"] == kering.Vrsn_2_0
    assert captured["kind"] == kering.Kinds.json
    assert captured["removed"] == [client_doer]
    assert "invalid response" not in caplog.text.lower()


def test_remote_detail_lookup_preserves_organizer_metadata(monkeypatch):
    from locksmith.core import remoting

    class FakeOrganizer:
        def __init__(self, hby):
            self.hby = hby

        def get(self, pre):
            assert pre == "REMOTE_AID"
            return {
                "alias": "Remote One",
                "oobi": "https://remote.example/oobi/REMOTE_AID/controller",
            }

    monkeypatch.setattr(remoting.organizing, "Organizer", FakeOrganizer)

    kever = SimpleNamespace(sn=7, dater=None)
    app = SimpleNamespace(
        vault=SimpleNamespace(
            hby=SimpleNamespace(
                kevers={"REMOTE_AID": kever},
                db=SimpleNamespace(
                    ends=SimpleNamespace(getTopItemIter=lambda: iter(())),
                    clonePreIter=lambda pre: iter(()),
                ),
            )
        )
    )

    details = remoting.get_remote_id_details(app, "REMOTE_AID")

    assert details["alias"] == "Remote One"
    assert details["oobi"] == "https://remote.example/oobi/REMOTE_AID/controller"
    assert details["sequence_number"] == 7


@pytest.fixture
def ipex_vaults(monkeypatch, tmp_path, mailbox_routes):
    """Real persistent sessions with every store confined to this test directory."""
    from keri.app import configing, keeping, notifying, storing
    from keri.acdc.registering import RegBaser
    from keri.db.basing import Baser
    from locksmith.core import apping, vaulting

    for cls in (configing.Configer, keeping.Keeper, notifying.Noter,
                storing.Mailboxer, RegBaser, Baser, LocksmithBaser):
        monkeypatch.setattr(cls, 'HeadDirPath', str(tmp_path))
    sessions = []

    def open_session(name, base='', *, registry_services=False):
        hby = habbing.Habery(name=name, base=base, temp=False, salt='0AAwMTIzNDU2Nzg5YWJjZGVm')
        mailbox_routes(hby)
        rgy = registraring.Regery(hby=hby, name=name, base=base, temp=False)
        app = apping.LocksmithApplication.__new__(apping.LocksmithApplication)
        app.name, app.hby, app.rgy = name, hby, rgy
        app.plugin_manager = SimpleNamespace(on_vault_closed=lambda *a, **k: None,
                                             get_witness_batches=lambda *a: [])
        # These exchange fixtures isolate native crypto and durable wallet state.
        # Observer transport has dedicated worker/socket tests. Keep the real
        # service gate only when a test explicitly requests that boundary.
        from locksmith.core import credentialing
        with monkeypatch.context() as construction:
            if not registry_services:
                construction.setattr(credentialing, 'require_registry_evidence', lambda *args: None)
            app.vault = vaulting.Vault(app, hby, rgy)
        if not registry_services:
            app.vault.doers.remove(app.vault.registry_evidence)
            app.vault.registry_evidence = None
        # Use the production scheduler and close path; no network pollers are configured.
        doist = doing.Doist(doers=[app.vault], tock=0.03125)
        doist.enter()
        app.qtask = SimpleNamespace(shutdown=lambda: None, cleanup=doist.exit,
                                    extend=doist.extend, run=doist.recur)
        sessions.append(app)
        return app

    yield open_session
    for app in sessions:
        app.close_vault()


def _deliver_ipex(vault, stream, *, deferred=False):
    """Feed one complete mailbox frame through the actual mailbox doer."""
    if stream:
        vault.mbx.messages.append((bytearray(stream), None))
    gen = vault.mbx.msgDo(tymth=lambda: 0.0)
    try:
        for _ in range(1024):
            delay = next(gen)
            if deferred and delay:
                assert list(vault.db.inbox.getTopItemIter())
                return
            if not vault.mbx.messages and not list(vault.db.inbox.getTopItemIter()):
                return
        pytest.fail('Mailbox processing did not drain queued and retained frames after 1024 advances')
    finally:
        gen.close()


def _retry_ipex(vault):
    gen = vault.mbx.escrowDo(tymth=lambda: 0.0)
    next(gen)
    next(gen)
    gen.close()


def _ipex_status(vault, said):
    if vault.exc.complete(said):
        return 'protocol_verified'
    if vault.hby.db.epse.get((said,)) is not None:
        return 'pending_verification'
    return 'unverified'


def _conversation(vault, xid):
    return sorted((serder for _, serder in vault.hby.db.exns.getTopItemIter()
                   if serder.said == xid or serder.ked.get('x') == xid), key=lambda serder: serder.ked['dt'])


def _ipex_fixture(issuer, holder, learn_peers=True, delegated=False):
    """Prepare anchored registry/TEL data; this is not observer ingestion."""
    from keri.acdc import Registrar, acdcmap
    from keri.core import Diger, Number, messagize

    delegator = issuer.hby.makeHab(name='delegator') if delegated else None
    ih = issuer.hby.makeHab(name='issuer', delpre=delegator.pre if delegated else None)
    if delegated:
        inception = ih.kever.serder
        delegator.interact(data=[{'i': ih.pre, 's': '0', 'd': inception.said}])
        issuer.hby.db.aess.pin((ih.pre, inception.said),
                               (Number(num=delegator.kever.sn), Diger(qb64=delegator.kever.serder.said)))
    hh = holder.hby.makeHab(name='holder')
    registrar = Registrar(rgy=issuer.vault.rgy)
    reg = registrar.makeRegistry(name='fixture', prefix=ih.pre)
    rip = issuer.vault.rgy.store.event(reg.regk)

    def anchor(event):
        ih.interact(data=[dict(i=reg.regk, s=event.sad['n'], d=event.said)],
                    gvrsn=kering.Vrsn_2_0)
        assert reg.anchorMsg(event.said)

    anchor(rip)
    acdc = acdcmap(israid=ih.pre, regid=reg.regk,
                   attribute=dict(d='', LEI='254900OPPU84GM83MG36'), iseaid=hh.pre)
    blinder, issued = registrar.issue(reg, acdc=acdc, state='issued')
    anchor(issued)
    if learn_peers:
        from locksmith.core.remoting import identifier_introduction
        _deliver_ipex(holder.vault, identifier_introduction(ih))
        _deliver_ipex(issuer.vault, identifier_introduction(hh))
    proofed = messagize(serder=acdc, bonds=[blinder.data], framed=False,
                        gvrsn=kering.Vrsn_2_0)
    return ih, hh, reg, rip, issued, acdc, proofed


@pytest.fixture
def ipex_mailbox(monkeypatch):
    """Forward native streams through a separate witness's HTTP endpoint and mailbox."""
    import falcon
    from hio.core import http, tcp
    from keri.app import forwarding, indirecting as kerindirecting, storing
    from keri.core import parsing
    from keri.db import openLMDB
    from keri.peer import exchanging
    from locksmith.core.ipexing import submit

    with habbing.openHab(name='ipex-witness', transferable=False, temp=True,
                         version=kering.Vrsn_2_0) as (hby, witness), \
            openLMDB(cls=storing.Mailboxer, name='ipex-witness') as mbx:
        parser = parsing.Parser(
            kvy=hby.kvy, framed=True, version=kering.Vrsn_2_0,
            exc=exchanging.Exchanger(hby=hby, handlers=[
                forwarding.ForwardHandler(hby=hby, mbx=mbx)]))
        endpoint = kerindirecting.HttpEnd(rxbs=parser.ims, mbx=mbx)
        app = falcon.App()
        app.add_route('/', endpoint)
        # Bind an ephemeral port and hold it, so no other listener can claim it
        # between selection and use. hio resolves .ha on bind but leaves .eha at
        # the requested port, which accept validates against.
        servant = tcp.Server(ha=('127.0.0.1', 0))
        assert servant.reopen()
        servant.eha = servant.ha
        port = servant.ha[1]
        server = http.Server(servant=servant, ha=servant.ha, app=app)
        doist = doing.Doist(doers=[http.ServerDoer(server=server)], tock=0.03125)
        doist.enter()

        def forward(sender, receiver, hab, exn, stream, queued=False, outcome='transport_submitted',
                    *, query=False, timeout=5):
            from locksmith.core.remoting import identifier_introduction
            recipient = receiver.hby.habByPre(exn.sad['ri'])
            _deliver_ipex(sender.vault, identifier_introduction(recipient))
            topic = f'{exn.sad["ri"]}/credential'
            before = len(list(mbx.cloneTopicIter(topic=topic)))
            with monkeypatch.context() as patch:
                patch.setattr(hab, 'endsFor', lambda pre: {
                    kering.Roles.mailbox: {
                        witness.pre: {'http': f'http://127.0.0.1:{port}'}}})
                events = []
                def record(name, kind, data):
                    events.append((kind, data))
                sender.vault.signals.doer_event.connect(record)
                if not queued:
                    submit(sender.vault, hab, exn, stream[exn.size:])
                try:
                    deadline = monotonic() + timeout
                    while not any(kind == outcome for kind, _ in events) and monotonic() < deadline:
                        doist.recur()
                        sender.qtask.run()
                        parser.parse(local=False)
                        hby.kvy.processEscrows()
                        parser.exc.processEscrow()
                        sleep(0.001)
                    assert any(kind == outcome and data.get('said') == exn.said
                               for kind, data in events), events
                finally:
                    sender.vault.signals.doer_event.disconnect(record)
            assert hab.pre in hby.kevers
            rows = list(mbx.cloneTopicIter(topic=topic, fn=before))
            carried = []
            for _, _, message in rows:
                item, = parsing.Parser(version=kering.Vrsn_2_0).parse(
                    ims=bytearray(message), processive=False)
                carried.append(item.serder)
                _deliver_ipex(receiver.vault, message, deferred=query and item.serder.ilk == 'qry')
            if query:
                assert carried[-2].raw == exn.raw
                assert carried[-1].route == '/ipex/dhke' and carried[-1].ilk == 'qry'
                carried.pop()
            else:
                assert carried[-1].raw == exn.raw
            assert all(item.ilk in ('icp', 'rot', 'ixn', 'dip', 'drt', 'rpy')
                       for item in carried[:-1])
            assert receiver.hby.db.ends.get((hab.pre, kering.Roles.mailbox, hab.pre)).allowed
            return carried

        try:
            yield forward
        finally:
            doist.exit()


@pytest.mark.parametrize('anchored', [False, True])
def test_ipex_sessions_five_messages_retry_reopen_and_prune(
        ipex_vaults, ipex_mailbox, monkeypatch, anchored):
    from keri.acdc import ipexing
    from keri.peer import exchanging
    from keri.core import kraming
    from keri.help import helping
    from datetime import timedelta

    issuer, holder = ipex_vaults('issuer-session'), ipex_vaults('holder-session')
    ih, hh, reg, rip, issued, acdc, proofed = _ipex_fixture(issuer, holder, learn_peers=False)
    assert holder.hby.db.states.get(ih.pre) is None
    assert issuer.hby.db.states.get(hh.pre) is None
    messages = []
    schema = acdc.sad['s']['$id']

    def send(sender, receiver, hab, message):
        exn, atc = message
        stream = prepare(sender.vault, hab, exn, atc)
        ipex_mailbox(sender, receiver, hab, exn, stream)
        messages.append((exn, stream))
        return exn

    for app in (issuer, holder):
        assert app.vault.kvy.kramer.enabled is True
        assert app.vault.kvy.kramer is app.vault.kramer
        assert app.hby.db.kramCTYP.get('~').sl == 300000
        assert app.vault.mbx.parser.exc is app.vault.exc

    apply = send(holder, issuer, hh, ipexing.apply(
        hh, ih.pre, 'Apply', modifiers=dict(dp=[[[schema, '/', []]]]), ax=[anchored]))
    offer = send(issuer, holder, ih, ipexing.offer(
        ih, 'Offer', acdc, apply=apply, ax=[anchored]))
    agree = send(holder, issuer, hh, ipexing.agree(hh, 'Agree', offer))
    grant = send(issuer, holder, ih, ipexing.grant(
        ih, hh.pre, 'Grant', proofed, agree=agree, ax=[anchored]))
    assert holder.hby.kevers[ih.pre].sn == ih.kever.sn
    assert _ipex_status(holder.vault, grant.said) == 'pending_verification'
    assert holder.hby.db.exns.get((grant.said,)) is None
    assert holder.vault.notifier.getNoteCnt() == 1  # offer only
    _retry_ipex(holder.vault)
    assert _ipex_status(holder.vault, grant.said) == 'pending_verification'
    # With the service worker intentionally absent, proof cues remain available
    # for its consumer instead of being discarded by the mailbox loop.
    assert {'kin': 'proof', 'said': grant.said} in holder.vault.exc.cues
    assert not holder.vault.kramer.cues

    # Prepared component evidence deliberately arrives after the grant.
    holder.vault.rgy.store.accept(reg.regk, 0, rip)
    holder.vault.rgy.store.accept(reg.regk, 1, issued)
    _retry_ipex(holder.vault)
    assert _ipex_status(holder.vault, grant.said) == 'protocol_verified'
    assert holder.vault.notifier.getNoteCnt() == 2
    hh.rotate()
    admit = send(holder, issuer, hh, ipexing.admit(hh, 'Admit', grant))
    assert issuer.hby.kevers[hh.pre].lastEst == hh.kever.lastEst
    assert _ipex_status(issuer.vault, admit.said) == 'protocol_verified'
    assert issuer.vault.notifier.getNoteCnt() == 3

    for app in (issuer, holder):
        assert len(_conversation(app.vault, apply.said)) == 5
        for exn, stream in messages:
            assert app.hby.db.kramTMSC.get((exn.pre, apply.said, exn.said)) is not None
            _deliver_ipex(app.vault, stream)
        assert app.vault.notifier.getNoteCnt() == (3 if app is issuer else 2)

    assert issuer.hby.db.path != holder.hby.db.path
    assert issuer.vault.rgy.baser.path != holder.vault.rgy.baser.path
    old_hab, old_rgy = ih, issuer.vault.rgy
    regk, xid = reg.regk, apply.said
    old_stores = [issuer.hby.db, issuer.hby.ks, issuer.rgy.baser, issuer.vault.db,
                  issuer.vault.rep.mbx, issuer.vault.notifier.noter]
    issuer.close_vault()
    holder.close_vault()
    assert all(not store.opened for store in old_stores)
    issuer, holder = ipex_vaults('issuer-session'), ipex_vaults('holder-session')
    assert issuer.hby.habByName('issuer') is not old_hab
    assert issuer.vault.rgy is not old_rgy
    assert issuer.vault.rgy.registryByName('fixture').regk == regk
    assert holder.vault.rgy.store.seqEvent(regk, 1).said == issued.said
    future = helping.nowUTC() + timedelta(days=2)
    monkeypatch.setattr(helping, 'nowUTC', lambda: future)
    for app in (issuer, holder):
        # Exercise the library's actual temporary-state pruning doer.
        pruner = kraming.Pruner(app.vault.kramer, tock=1.0)
        # Advance only prune time. Durable evidence verification ignores KRAM age.
        prune = pruner.do(tymth=lambda: 0.0)
        next(prune)
        prune.close()
        assert list(app.hby.db.kramTMSC.getTopItemIter()) == []
        recovered = _conversation(app.vault, xid)
        assert [m.said for m in recovered] == [m.said for m, _ in messages]
        for exn in recovered:
            assert exchanging.verify(app.hby, exn)
            assert exchanging.serializeMessage(app.hby, exn.said)
            if anchored and exn.route in ('/ipex/agree', '/ipex/grant', '/ipex/admit'):
                assert len(app.hby.db.ests.get((exn.said, exn.pre))) == 1
        assert len(exchanging.loadParsedNestedSubstreams(app.hby, grant.said)) == 1
        assert app.vault.notifier.getNoteCnt() == (3 if app is issuer else 2)


def test_ipex_rejects_invalid_proof_wrong_recipient_and_unsigned_messages(ipex_vaults):
    from keri.acdc import ipexing, acdcmap
    issuer, holder = ipex_vaults('invalid-issuer'), ipex_vaults('invalid-holder')
    ih, hh, reg, rip, issued, acdc, proofed = _ipex_fixture(issuer, holder)
    holder.vault.rgy.store.accept(reg.regk, 0, rip)
    holder.vault.rgy.store.accept(reg.regk, 1, issued)
    other = ipex_vaults('outsider')
    other.hby.makeHab(name='outsider')
    _deliver_ipex(other.vault, ih.replay(gvrsn=kering.Vrsn_2_0))

    # A signed outer grant cannot authenticate a substituted credential node.
    substituted = acdcmap(israid=ih.pre, regid=reg.regk,
                          attribute=dict(d='', LEI='different'), iseaid=hh.pre)
    invalid_origin = substituted.raw + proofed[acdc.size:]
    invalid, atc = ipexing.grant(ih, hh.pre, 'Invalid binding', invalid_origin)
    with pytest.raises(kering.ValidationError):
        prepare(issuer.vault, ih, invalid, atc)
    _deliver_ipex(holder.vault, invalid.raw + atc)
    _retry_ipex(holder.vault)
    assert _ipex_status(holder.vault, invalid.said) == 'unverified'
    assert holder.hby.db.exns.get((invalid.said,)) is None
    assert holder.vault.notifier.getNoteCnt() == 0

    exn, atc = ipexing.apply(ih, hh.pre, 'Only for holder', modifiers=dict(dp=[[]]))
    _deliver_ipex(other.vault, exn.raw + atc)
    assert _ipex_status(other.vault, exn.said) == 'unverified'
    assert other.vault.notifier.getNoteCnt() == 0
    # Parser consumes a well-framed but unsigned native exchange, without saving it.
    unsigned = exn.raw + Counter.enclose(qb64=b'', code=Codens.AttachmentGroup,
                                          version=kering.Vrsn_2_0)
    _deliver_ipex(holder.vault, unsigned)
    assert _ipex_status(holder.vault, exn.said) != 'protocol_verified'
    assert holder.vault.notifier.getNoteCnt() == 0
    assert not list(other.hby.db.enst.getTopItemIter())


def test_ipex_missing_sender_key_requires_key_history_before_redelivery(ipex_vaults):
    from keri.acdc import ipexing

    sender, receiver = ipex_vaults('kel-sender'), ipex_vaults('kel-receiver')
    sh = sender.hby.makeHab(name='sender')
    rh = receiver.hby.makeHab(name='receiver')
    exn, atc = ipexing.apply(sh, rh.pre, 'Need sender KEL', modifiers=dict(dp=[[]]))
    _deliver_ipex(receiver.vault, exn.raw + atc)
    assert _ipex_status(receiver.vault, exn.said) != 'protocol_verified'
    assert receiver.vault.notifier.getNoteCnt() == 0
    assert receiver.hby.db.exns.get((exn.said,)) is None
    _deliver_ipex(receiver.vault, sh.replay(gvrsn=kering.Vrsn_2_0))
    # Before KRAM handoff, the native policy permits redelivery after sender KEL arrives.
    _deliver_ipex(receiver.vault, exn.raw + atc)
    assert _ipex_status(receiver.vault, exn.said) == 'protocol_verified'
    assert receiver.vault.notifier.getNoteCnt() == 1


@pytest.mark.parametrize('gvrsn', [kering.Vrsn_1_0, kering.Vrsn_2_0])
@pytest.mark.parametrize('kind', [kering.Kinds.json, kering.Kinds.cbor, kering.Kinds.mgpk])
def test_mailbox_accepts_v1_key_events_and_rejects_legacy_ipex(ipex_vaults, gvrsn, kind):
    from keri.acdc import ipexing
    from keri.vc import protocoling

    sender, receiver = ipex_vaults('mixed-sender'), ipex_vaults('mixed-receiver')
    sh = sender.hby.makeHab(name='sender', version=kering.Vrsn_1_0, kind=kind)
    rh = receiver.hby.makeHab(name='receiver')
    _deliver_ipex(receiver.vault, sh.msgOwnEvent(sn=0, gvrsn=gvrsn))
    assert receiver.hby.kevers[sh.pre].serder.pvrsn == kering.Vrsn_1_0
    sh.interact()
    query = SerderKERI(raw=rh.query(pre=sh.pre, src=sh.pre, route='logs',
                                    version=kering.Vrsn_2_0, gvrsn=kering.Vrsn_2_0))
    sender.hby.kvy.processQuery(query, source=coring.Prefixer(qb64=rh.pre))
    replay = next(cue for cue in sender.hby.kvy.cues if cue['kin'] == 'replay')
    _deliver_ipex(receiver.vault, b''.join(replay['msgs']))
    assert receiver.hby.kevers[sh.pre].sn == 1
    receiptor = sender.hby.makeHab(name='receiptor', transferable=False)
    rserder = eventing.receipt(pre=sh.pre, sn=sh.kever.sn, said=sh.kever.serder.said,
                               version=kering.Vrsn_1_0, kind=kind)
    receipt = eventing.messagize(
        serder=rserder, cigars=receiptor.sign(ser=sh.kever.serder.raw, indexed=False),
        gvrsn=gvrsn, framed=True)
    _deliver_ipex(receiver.vault, receipt)
    receipts = receiver.hby.db.rcts.get(keys=(sh.pre, sh.kever.serder.said))
    assert any(verfer.qb64 == receiptor.pre for verfer, _ in receipts)
    old, old_atc = protocoling.ipexApplyExn(sh, rh.pre, 'Legacy', 'schema', {})
    _deliver_ipex(receiver.vault, old.raw + old_atc)
    assert not receiver.vault.exc.complete(old.said)
    new, new_atc = ipexing.apply(sh, rh.pre, 'Native', modifiers=dict(dp=[[]]))
    receiver.vault.mbx.messages.append((bytearray(b'{malformed'), None))
    _deliver_ipex(receiver.vault, new.raw + new_atc)
    assert receiver.vault.exc.complete(new.said)
    outgoing, outgoing_atc = ipexing.apply(rh, sh.pre, 'Reply in a new conversation',
                                         modifiers={'dp': [[]]})
    assert prepare(receiver.vault, rh, outgoing, outgoing_atc)
    assert receiver.vault.notifier.getNoteCnt() == 1


@pytest.mark.real_routes
def test_native_ipex_submission_retries_failed_delivery_across_reopen(
        ipex_vaults, ipex_mailbox, monkeypatch):
    from datetime import timedelta
    from keri.acdc import ipexing
    from keri.help import helping
    from keri.peer import exchanging
    from locksmith.core.ipexing import retry, start, submit

    sender, receiver = ipex_vaults('submit-sender'), ipex_vaults('submit-receiver')
    sh, rh = sender.hby.makeHab(name='sender'), receiver.hby.makeHab(name='receiver')
    from locksmith.core.remoting import identifier_introduction
    from keri.app import forwarding

    with pytest.raises(kering.ConfigurationError, match='No explicit delivery route'):
        start(sender.vault, sh, rh.pre, 'Apply')
    receiver.hby.psr.parse(ims=bytearray(rh.makeLocScheme(url='http://127.0.0.1:1', scheme='http')))
    receiver.hby.psr.parse(ims=bytearray(rh.makeEndRole(eid=rh.pre, role=kering.Roles.mailbox)))
    _deliver_ipex(sender.vault, identifier_introduction(rh))
    with pytest.raises(kering.ConfigurationError, match='cannot receive replies'):
        start(sender.vault, sh, rh.pre, 'Apply')
    sender.hby.psr.parse(ims=bytearray(sh.makeLocScheme(url='http://127.0.0.1:1', scheme='http')))
    sender.hby.psr.parse(ims=bytearray(sh.makeEndRole(eid=sh.pre, role=kering.Roles.mailbox)))
    assert not list(sender.hby.db.exns.getTopItemIter())
    assert sh.kever.sn == 0
    exn, atc = ipexing.apply(sh, rh.pre, 'Submit', modifiers={'dp': [[]]})
    events = []
    sender.vault.signals.doer_event.connect(lambda name, kind, data: events.append(kind))
    submit(sender.vault, sh, exn, atc)
    retained = exchanging.serializeMessage(sender.hby, exn.said)
    now = helping.nowUTC()
    monkeypatch.setattr(helping, 'nowUTC', lambda: now)
    def unavailable(self, *args, **kwargs):
        raise TimeoutError('Mailbox unavailable')

    with monkeypatch.context() as patch:
        patch.setattr(forwarding.StreamPoster, 'sendDirect', unavailable)
        for attempt, delay in enumerate((30, 60, 120, 10), start=1):
            for _ in range(64):
                sender.qtask.run()
            record = sender.vault.db.outbox.get((exn.said,))
            assert record.attempts == attempt
            assert record.status == 'failed'
            now += timedelta(seconds=delay - 1)
            for _ in range(64):
                sender.qtask.run()
            assert sender.vault.db.outbox.get((exn.said,)).attempts == attempt
            now += timedelta(seconds=2)
    assert events.count('send_failed') == 4
    assert 'transport_submitted' not in events
    assert _ipex_status(sender.vault, exn.said) == 'protocol_verified'
    assert _ipex_status(receiver.vault, exn.said) == 'unverified'
    assert sender.vault.notifier.getNoteCnt() == 0

    sender.close_vault()
    sender = ipex_vaults('submit-sender')
    sh = sender.hby.habByName('sender')
    for _ in range(64):
        sender.qtask.run()
    record = sender.vault.db.outbox.get((exn.said,))
    assert record.status == 'failed' and record.attempts == 4
    retry(sender.vault, exn.said)
    ipex_mailbox(sender, receiver, sh, exn, retained, queued=True)
    record = sender.vault.db.outbox.get((exn.said,))
    assert record.status == 'submitted' and record.attempts == 1
    assert receiver.vault.exc.complete(exn.said)
    assert exchanging.serializeMessage(sender.hby, exn.said) == retained
    assert sh.kever.sn == 0


def test_mailbox_operator_and_recipient_cannot_learn_unpublished_role(ipex_vaults, ipex_mailbox, monkeypatch):
    from keri.acdc import ipexing
    from keri.app import forwarding

    sender, receiver = ipex_vaults('filtered-sender'), ipex_vaults('filtered-recipient')
    sh, rh = sender.hby.makeHab(name='sender'), receiver.hby.makeHab(name='recipient')
    pending = sender.hby.makeHab(name='unpublished-mailbox')
    role = sh.makeEndRole(eid=pending.pre, role=kering.Roles.mailbox)
    _deliver_ipex(sender.vault, role)
    assert sender.hby.db.ends.get((sh.pre, kering.Roles.mailbox, pending.pre)).allowed
    sender.vault.plugin_manager = SimpleNamespace(
        unpublished_mailboxes=lambda *_: {pending.pre}, messaging_status=lambda *_: None)

    outer = []
    messenger = forwarding.streamMessengerFrom
    def capture(*args, msg, **kwargs):
        outer.extend(frame.serder for frame in parsing.Parser(version=kering.Vrsn_2_0).parse(
            ims=bytearray(msg), processive=False))
        return messenger(*args, msg=msg, **kwargs)
    monkeypatch.setattr(forwarding, 'streamMessengerFrom', capture)
    exn, atc = ipexing.apply(sh, rh.pre, 'Apply', modifiers={'dp': [[]]})
    inner = ipex_mailbox(sender, receiver, sh, exn, exn.raw + atc)
    assert receiver.vault.exc.complete(exn.said)
    unpublished = SerderKERI(raw=role).said
    assert unpublished not in [serder.said for serder in inner]
    assert outer[0].said == sh.iserder.said
    assert unpublished not in [serder.said for serder in outer]
    assert receiver.hby.db.ends.get((sh.pre, kering.Roles.mailbox, pending.pre)) is None


@pytest.mark.real_routes
@pytest.mark.parametrize('role', [kering.Roles.controller, kering.Roles.agent])
def test_ipex_delivers_to_direct_peer_with_mailbox_role(ipex_vaults, monkeypatch, role):
    from keri.acdc import ipexing as native
    from keri.app import forwarding
    from locksmith.core import ipexing

    sender, receiver = ipex_vaults('direct-sender'), ipex_vaults('direct-receiver')
    sh, rh = sender.hby.makeHab(name='sender'), receiver.hby.makeHab(name='receiver')
    mailbox = receiver.hby.makeHab(name='mailbox')
    tcp = receiver.hby.makeHab(name='tcp')
    _deliver_ipex(sender.vault, sh.makeLocScheme(url='http://127.0.0.1:1')
                  + sh.makeEndRole(eid=sh.pre, role=kering.Roles.controller))
    _deliver_ipex(sender.vault, rh.replay() + tcp.replay()
                  + tcp.makeLocScheme(url='tcp://127.0.0.1:4', scheme='tcp')
                  + rh.makeEndRole(eid=tcp.pre, role=role))
    with pytest.raises(ipexing.MissingRouteError, match='HTTP or HTTPS'):
        ipexing._require_route(sender.vault, sh, rh.pre)
    _deliver_ipex(sender.vault, mailbox.replay() + mailbox.makeLocScheme(url='http://127.0.0.1:3')
                  + rh.makeEndRole(eid=mailbox.pre, role=kering.Roles.mailbox))
    assert delivery_route(sh, rh.pre) == (kering.Roles.mailbox, {
        mailbox.pre: {'http': 'http://127.0.0.1:3'}})
    _deliver_ipex(sender.vault, rh.makeLocScheme(url='http://127.0.0.1:2')
                  + rh.makeEndRole(eid=rh.pre, role=role))

    def receive(hab, pre, urls, msg, **kwargs):
        assert pre == rh.pre
        _deliver_ipex(receiver.vault, msg)
        return doing.DoDoer(doers=[])

    monkeypatch.setattr(forwarding, 'streamMessengerFrom', receive)
    exn, atc = native.apply(sh, rh.pre, 'Apply', modifiers={'dp': [[]]})
    ipexing.submit(sender.vault, sh, exn, atc)
    for _ in range(64):
        sender.qtask.run()
    assert sender.vault.db.outbox.get((exn.said,)).status == 'submitted'
    assert receiver.vault.exc.complete(exn.said)
    assert receiver.hby.db.ends.get((sh.pre, kering.Roles.controller, sh.pre)).allowed


@pytest.mark.real_routes
@pytest.mark.parametrize('role', [kering.Roles.controller, kering.Roles.agent,
                                  kering.Roles.mailbox])
@pytest.mark.parametrize('mixed', [False, True])
def test_ipex_outbox_rechecks_revoked_route_before_send(ipex_vaults, monkeypatch, role, mixed):
    from keri.acdc import ipexing as native
    from keri.app import forwarding
    from keri.peer import exchanging
    from locksmith.core import ipexing
    sender = ipex_vaults('route-recheck')
    hab, peer = sender.hby.makeHab(name='sender'), sender.hby.makeHab(name='peer')
    for endpoint in (hab, peer):
        sender.hby.psr.parse(ims=bytearray(endpoint.makeLocScheme(url='http://127.0.0.1:1')))
    sender.hby.psr.parse(ims=bytearray(hab.makeEndRole(eid=hab.pre, role=kering.Roles.mailbox)))
    sender.hby.psr.parse(ims=bytearray(peer.makeEndRole(eid=peer.pre, role=role)))
    if mixed:
        active = sender.hby.makeHab(name='active-endpoint')
        sender.hby.psr.parse(ims=bytearray(active.makeLocScheme(url='http://127.0.0.1:2')))
        sender.hby.psr.parse(ims=bytearray(peer.makeEndRole(eid=active.pre, role=role)))
    deliveries = []
    def unavailable(self, hab, ends, msg):
        deliveries.append(ends)
        raise TimeoutError('Endpoint unavailable')
    monkeypatch.setattr(forwarding.StreamPoster, 'sendDirect', unavailable)
    exn, atc = native.apply(hab, peer.pre, 'Apply', modifiers={'dp': [[]]})
    ipexing.submit(sender.vault, hab, exn, atc)
    retained = exchanging.serializeMessage(sender.hby, exn.said)
    sender.hby.psr.parse(ims=bytearray(peer.makeEndRole(
        eid=peer.pre, role=role, allow=False)))
    for _ in range(64):
        sender.qtask.run()
    record = sender.vault.db.outbox.get((exn.said,))
    if mixed:
        assert record.status == 'failed' and record.attempts == 1
        assert not record.missing_route
        assert deliveries == [{active.pre: {'http': 'http://127.0.0.1:2'}}]
    else:
        assert record.status == 'blocked' and record.attempts == 0
        assert record.missing_route
        assert deliveries == []
    sender.hby.psr.parse(ims=bytearray(peer.makeEndRole(
        eid=peer.pre, role=role, allow=True)))
    ipexing.retry(sender.vault, exn.said)
    for _ in range(64):
        sender.qtask.run()
    record = sender.vault.db.outbox.get((exn.said,))
    assert record.status == 'failed' and record.attempts == 1
    assert not record.missing_route
    expected = {peer.pre: {'http': 'http://127.0.0.1:1'}}
    if mixed:
        expected[active.pre] = {'http': 'http://127.0.0.1:2'}
    if role == kering.Roles.mailbox:
        [(eid, urls)] = deliveries[-1].items()
        assert urls == expected[eid]
    else:
        assert deliveries[-1] == expected
    assert len(deliveries) == (2 if mixed else 1)
    assert exchanging.serializeMessage(sender.hby, exn.said) == retained


def test_ipex_outbox_yields_during_history_scan(ipex_vaults, monkeypatch):
    from contextlib import closing
    from keri.acdc import ipexing as native
    from keri.app import forwarding
    from locksmith.core import ipexing
    from locksmith.db.basing import IpexSubmission

    sender = ipex_vaults('outbox-history')
    hab = sender.hby.makeHab(name='sender')
    peer = sender.hby.makeHab(name='peer')
    outbox = sender.vault.db.outbox
    # Seed completed history before the queued message in one transaction.
    history_count = 2048
    with sender.vault.db.env.begin(write=True) as txn:
        for index in range(history_count):
            txn.put(f'0{index:08}'.encode(), outbox._ser(IpexSubmission(status='submitted')),
                    db=outbox.sdb)
    exn, atc = native.apply(hab, peer.pre, 'Apply', modifiers={'dp': [[]]})
    ipexing.submit(sender.vault, hab, exn, atc)
    scanned, opened, closed, progress, events = [], [], [], [], []
    records = outbox.getTopItemIter
    def observe_records(*args, **kwa):
        opened.append(True)
        try:
            with closing(records(*args, **kwa)) as items:
                for item in items:
                    scanned.append(item[0])
                    yield item
        finally:
            closed.append(True)
    monkeypatch.setattr(outbox, 'getTopItemIter', observe_records)
    def sibling(tymth, tock=0.0, **opts):
        while True:
            progress.append(len(scanned))
            yield tock
    sender.vault.extend([doing.doify(sibling)])
    def unavailable(self, *args, **kwargs):
        raise TimeoutError('Mailbox unavailable')
    monkeypatch.setattr(forwarding.StreamPoster, 'sendDirect', unavailable)
    sender.vault.signals.doer_event.connect(lambda *event: events.append(event))
    # A sibling must run after scanning starts and before all records are read.
    # A scan performed in one turn cannot expose an intermediate record count.
    for _ in range(512):
        sender.qtask.run()
        during_scan = any(0 < count < history_count + 1 for count in progress)
        if during_scan:
            break
    assert during_scan, 'Outbox history scan did not yield to other vault work before completion'
    assert not events
    assert outbox.get((exn.said,)).status == 'pending'
    sender.close_vault()
    assert opened == closed, 'Closing the vault left a scan iterator open'
    sender = ipex_vaults('outbox-history')
    sender.vault.signals.doer_event.connect(lambda *event: events.append(event))
    for _ in range(512):
        sender.qtask.run()
        record = sender.vault.db.outbox.get((exn.said,))
        if record.status == 'failed':
            break
    assert record.status == 'failed' and record.attempts == 1
    assert events[-1][1] == 'send_failed'


@pytest.mark.real_routes
def test_ipex_never_falls_back_to_witness_after_receipt_wait(ipex_vaults, monkeypatch):
    from keri.acdc import ipexing as native
    from keri.app import forwarding
    from locksmith.core import ipexing

    app = ipex_vaults('changed-route')
    sender = app.hby.makeHab(name='sender')
    witness = app.hby.makeHab(name='witness', transferable=False)
    peer = app.hby.makeHab(name='peer', wits=[witness.pre], toad=1)
    for hab in (sender, witness, peer):
        app.hby.psr.parse(ims=bytearray(hab.makeLocScheme(url='http://127.0.0.1:1')))
    app.hby.psr.parse(ims=bytearray(sender.makeEndRole(eid=sender.pre, role=kering.Roles.mailbox)))
    assert delivery_route(sender, peer.pre) is None
    app.hby.psr.parse(ims=bytearray(peer.makeEndRole(eid=peer.pre, role=kering.Roles.mailbox)))
    exn, atc = native.apply(sender, peer.pre, 'Apply', modifiers={'dp': [[]]})
    ipexing.submit(app.vault, sender, exn, atc)
    deliveries = []
    monkeypatch.setattr(forwarding.StreamPoster, 'sendDirect', lambda self, *a, **kw: deliveries.append(self.recp))
    monkeypatch.setattr(ipexing, '_pending_anchors', lambda *_: [(sender, sender.kever.serder)])

    def receipt(self, *args):
        yield self.tock
        # Removing the role would make native StreamPoster choose a witness.
        app.hby.db.ends.rem(keys=(peer.pre, kering.Roles.mailbox, peer.pre))

    monkeypatch.setattr(ipexing.SendIpexDoer, 'receipt', receipt)
    doist = doing.Doist(doers=[ipexing.SendIpexDoer(vault=app.vault, said=exn.said)], tock=0.03125)
    doist.enter()
    try:
        for _ in range(64):
            doist.recur()
    finally:
        doist.exit()
    record = app.vault.db.outbox.get((exn.said,))
    assert record.status == 'blocked' and record.missing_route
    assert deliveries == []


@pytest.mark.parametrize('delegated', [False, True])
def test_native_ipex_submission_carries_foreign_issuer_kel(ipex_vaults, ipex_mailbox, delegated):
    from keri.acdc import ipexing

    issuer, holder = ipex_vaults('presentation-issuer'), ipex_vaults('presentation-holder')
    verifier = ipex_vaults('presentation-verifier')
    vh = verifier.hby.makeHab(name='verifier')
    ih, hh, reg, rip, issued, _, proofed = _ipex_fixture(
        issuer, holder, learn_peers=False, delegated=delegated)

    first, atc = ipexing.grant(ih, hh.pre, 'Issue', proofed)
    stream = prepare(issuer.vault, ih, first, atc)
    ipex_mailbox(issuer, holder, ih, first, stream)
    assert _ipex_status(holder.vault, first.said) == 'pending_verification'
    # The holder already obtained the credential's registry evidence. The
    # verifier must still learn the KEL through the production sending path.
    holder.vault.rgy.store.accept(reg.regk, 0, rip)
    holder.vault.rgy.store.accept(reg.regk, 1, issued)
    _retry_ipex(holder.vault)
    assert holder.vault.exc.complete(first.said)

    grant, atc = ipexing.grant(hh, vh.pre, 'Present', proofed)
    stream = prepare(holder.vault, hh, grant, atc)
    assert verifier.hby.db.states.get(ih.pre) is None
    assert verifier.hby.db.states.get(hh.pre) is None
    carried = ipex_mailbox(holder, verifier, hh, grant, stream)
    expected = [(hh.pre, 0)]
    if delegated:
        expected.extend([(ih.kever.delpre, 0), (ih.kever.delpre, 1)])
    expected.extend([(ih.pre, 0), (ih.pre, 1), (ih.pre, 2)])
    assert [(event.pre, event.sn) for event in carried[:-1] if event.ilk != 'rpy'] == expected
    assert verifier.hby.kevers[ih.pre].sn == ih.kever.sn
    assert verifier.hby.kevers[hh.pre].sn == hh.kever.sn
    assert _ipex_status(verifier.vault, grant.said) == 'pending_verification'
    assert list(verifier.vault.rgy.baser.evts.getTopItemIter()) == []
    assert list(verifier.vault.db.accepted.getTopItemIter()) == []

    verifier.close_vault()
    verifier = ipex_vaults('presentation-verifier')
    assert verifier.hby.db.states.get(hh.pre) is not None
    request, atc = ipexing.apply(hh, vh.pre, 'After reopening', modifiers={'dp': [[]]})
    stream = prepare(holder.vault, hh, request, atc)
    ipex_mailbox(holder, verifier, hh, request, stream)
    assert verifier.vault.exc.complete(request.said)


def test_expired_ipex_grant_recovers_in_a_fresh_conversation(ipex_vaults, monkeypatch):
    from datetime import timedelta
    from keri.acdc import ipexing
    from keri.help import helping

    issuer, holder = ipex_vaults('expiry-issuer'), ipex_vaults('expiry-holder')
    ih, hh, reg, rip, issued, acdc, proofed = _ipex_fixture(issuer, holder)
    schema = acdc.sad['s']['$id']

    def deliver(sender, receiver, hab, message):
        exn, atc = message
        _deliver_ipex(receiver.vault, prepare(sender.vault, hab, exn, atc))
        return exn

    def negotiate():
        apply = deliver(holder, issuer, hh, ipexing.apply(
            hh, ih.pre, 'Apply', modifiers={'dp': [[[schema, '/', []]]]}))
        offer = deliver(issuer, holder, ih, ipexing.offer(ih, 'Offer', acdc, apply=apply))
        agree = deliver(holder, issuer, hh, ipexing.agree(hh, 'Agree', offer))
        grant = deliver(issuer, holder, ih, ipexing.grant(ih, hh.pre, 'Grant', proofed, agree=agree))
        return apply, agree, grant

    apply, agree, grant = negotiate()
    assert _ipex_status(holder.vault, grant.said) == 'pending_verification'
    future = helping.nowUTC() + timedelta(seconds=holder.vault.exc.TimeoutPSE + 1)
    monkeypatch.setattr(helping, 'nowUTC', lambda: future)
    _retry_ipex(holder.vault)
    assert _ipex_status(holder.vault, grant.said) == 'unverified'
    holder.vault.rgy.store.accept(reg.regk, 0, rip)
    holder.vault.rgy.store.accept(reg.regk, 1, issued)
    _retry_ipex(holder.vault)
    assert _ipex_status(holder.vault, grant.said) == 'unverified'
    retry, atc = ipexing.grant(ih, hh.pre, 'Retry', proofed, agree=agree)
    with pytest.raises(kering.ValidationError):
        prepare(issuer.vault, ih, retry, atc)
    assert issuer.hby.db.erpy.get((agree.said,)).qb64 == grant.said

    # Advance between messages to meet KRAM's monotonic time requirement.
    def ticking_now():
        nonlocal future
        future += timedelta(milliseconds=1)
        return future

    monkeypatch.setattr(helping, 'nowUTC', ticking_now)
    fresh_apply, _, fresh_grant = negotiate()
    assert fresh_apply.said != apply.said
    assert _ipex_status(holder.vault, fresh_grant.said) == 'protocol_verified'
    assert _ipex_status(holder.vault, grant.said) == 'unverified'


def test_native_ipex_submission_timeout_closes_transport(ipex_vaults, monkeypatch):
    from hio.core.http import clienting
    from keri.acdc import ipexing
    from locksmith.core.ipexing import SendIpexDoer, submit

    sender, receiver = ipex_vaults('timeout-sender'), ipex_vaults('timeout-receiver')
    sh, rh = sender.hby.makeHab(name='sender'), receiver.hby.makeHab(name='receiver')
    exn, atc = ipexing.apply(sh, rh.pre, 'Submit', modifiers={'dp': [[]]})
    monkeypatch.setattr(sh, 'endsFor', lambda pre: {
        kering.Roles.controller: {rh.pre: {'http': 'http://127.0.0.1:9999'}}})
    # Only network service is inert. Use real Poster, messenger and HIO lifecycle.
    monkeypatch.setattr(clienting.Client, 'reopen', lambda *a, **k: None)
    monkeypatch.setattr(clienting.Client, 'service', lambda *a, **k: None)
    events = []
    sender.vault.signals.doer_event.connect(lambda name, kind, data: events.append(kind))
    submit(sender.vault, sh, exn, atc)
    doer = SendIpexDoer(sender.vault, exn.said)
    doist = doing.Doist(doers=[doer], tock=0.03125, limit=31.0)
    doist.do()
    assert doer.done is True
    assert not doer.deeds
    assert not doist.deeds
    assert events.count('send_failed') == 1
    assert 'transport_submitted' not in events
    assert _ipex_status(receiver.vault, exn.said) == 'unverified'


@pytest.mark.parametrize('failure', ['tls', 'connection', 'http-protocol', 'programming'])
def test_ipex_child_transport_failure_keeps_vault_running_and_retryable(
        ipex_vaults, monkeypatch, failure):
    import ssl
    from hio.core.http import clienting, httping
    from keri.acdc import ipexing as native
    from keri.help import helping
    from keri.peer import exchanging
    from locksmith.core import ipexing

    sender, receiver = ipex_vaults('child-sender'), ipex_vaults('child-receiver')
    sh, rh = sender.hby.makeHab(name='sender'), receiver.hby.makeHab(name='receiver')
    exn, atc = native.apply(sh, rh.pre, 'Submit', modifiers={'dp': [[]]})
    ipexing.submit(sender.vault, sh, exn, atc)
    retained = exchanging.serializeMessage(sender.hby, exn.said)
    events, closed, progress = [], [], []
    sender.vault.signals.doer_event.connect(lambda name, kind, data: events.append(kind))
    def sibling(tymth, tock=0.0, **opts):
        while True:
            progress.append(tymth())
            yield tock
    sender.vault.extend([doing.doify(sibling)])
    error = {'tls': ssl.SSLCertVerificationError('certificate verification failed'),
             'connection': ConnectionResetError('connection reset'),
             'http-protocol': httping.HTTPException('invalid HTTP response'),
             'programming': RuntimeError('unexpected transport bug')}[failure]
    def service(client):
        # Mailbox readers also send PUT key introductions. Fail only this
        # outbox endpoint so the test still measures the sender's boundary.
        if client.requester.port == 9999 and any(request['method'] == 'PUT' for request in client.requests):
            raise error
    close = clienting.Client.close
    def close_client(client):
        closed.append(client)
        close(client)
    with monkeypatch.context() as patch:
        patch.setattr(sh, 'endsFor', lambda pre: {
            kering.Roles.controller: {rh.pre: {'https': 'https://127.0.0.1:9999'}}})
        # Preserve native Poster, HTTP messenger, ClientDoer and HIO cleanup.
        # Substitute only the socket service failure and avoid opening a socket.
        patch.setattr(clienting.Client, 'reopen', lambda *a, **k: None)
        patch.setattr(clienting.Client, 'service', service)
        patch.setattr(clienting.Client, 'close', close_client)
        if failure == 'programming':
            with pytest.raises(RuntimeError, match='unexpected transport bug'):
                for _ in range(64):
                    sender.qtask.run()
        else:
            for _ in range(64):
                sender.qtask.run()
            before = len(progress)
            for _ in range(4):
                sender.qtask.run()
            assert len(progress) > before
    record = sender.vault.db.outbox.get((exn.said,))
    assert record.attempts == 1
    assert closed and all(not client.connector.opened for client in closed)
    assert exchanging.serializeMessage(sender.hby, exn.said) == retained
    assert 'transport_submitted' not in events
    assert _ipex_status(receiver.vault, exn.said) == 'unverified'
    if failure == 'programming':
        assert record.status == 'pending'
        assert 'send_failed' not in events
    else:
        assert events.count('send_failed') == 1
        assert record.status == 'failed' and record.error == str(error)
        assert record.retry_at > helping.nowUTC().timestamp()
        sender.close_vault()
        sender = ipex_vaults('child-sender')
        assert sender.vault.db.outbox.get((exn.said,)) == record
        ipexing.retry(sender.vault, exn.said)
        retried = sender.vault.db.outbox.get((exn.said,))
        assert retried.status == 'pending' and retried.attempts == 0
        assert exchanging.serializeMessage(sender.hby, exn.said) == retained


def test_native_ipex_cannot_fall_back_to_legacy_validation(ipex_vaults):
    from keri.core import exchange

    sender, receiver = ipex_vaults('downgrade-sender'), ipex_vaults('downgrade-receiver')
    sh, rh = sender.hby.makeHab(name='sender'), receiver.hby.makeHab(name='receiver')
    _deliver_ipex(receiver.vault, sh.replay(gvrsn=kering.Vrsn_2_0))
    # Missing native routing and dp fields do not make an envelope legacy.
    invalid = exchange(sender=sh.pre, receiver='', xid='', route='/ipex/apply',
                       modifiers={}, attributes={'m': 'Malformed native opener'},
                       pvrsn=kering.Vrsn_2_0, gvrsn=kering.Vrsn_2_0,
                       kind=kering.Kinds.json)
    wire = sh.endorse(invalid, last=False, framed=False, gvrsn=kering.Vrsn_2_0)
    _deliver_ipex(receiver.vault, wire)
    assert _ipex_status(receiver.vault, invalid.said) == 'unverified'
    assert not receiver.vault.exc.complete(invalid.said)
    assert receiver.vault.notifier.getNoteCnt() == 0


@pytest.mark.parametrize('verb', ['apply', 'grant'])
def test_saved_pre_xip_exchange_requires_restart(ipex_vaults, verb):
    from locksmith.core import ipexing
    from locksmith.db.basing import IpexSubmission

    app = ipex_vaults('pre-xip')
    sender, recipient = (app.hby.makeHab(name=name) for name in ('sender', 'recipient'))
    xid = coring.Diger(ser=b'pre-XIP transaction').qb64

    def saved(hab, peer, route, prior=''):
        exn = eventing.exchange(sender=hab.pre, receiver=peer.pre, xid=xid, prior=prior,
                                route='/ipex/' + route, modifiers={'dp': [[]]},
                                attributes={'m': '', 'ax': [True]}, pvrsn=kering.Vrsn_2_0, kind=kering.Kinds.json)
        app.hby.db.exns.pin((exn.said,), exn)
        app.vault.db.outbox.put((exn.said,), IpexSubmission())
        return exn

    # Earlier Keripy stored both openers and replies as EXNs.
    opener = saved(sender, recipient, verb)
    tip = recipient.kever.serder.said
    row, = ipexing.exchanges(app.vault)
    assert row['messages'][0].raw == opener.raw
    assert row['actions'] == [] and 'Start a new exchange' in row['problem']
    with pytest.raises(kering.ValidationError, match='older message format'):
        if verb == 'grant':
            ipexing.admit(app.vault, recipient, opener.said)
        else:
            ipexing.respond(app.vault, opener.said, 'Spurn')
    assert recipient.kever.serder.said == tip
    assert app.vault.db.receipts.get((recipient.pre, opener.said)) is None
    assert app.hby.db.erpy.get((opener.said,)) is None

    first_reply = saved(recipient, sender, 'spurn', prior=opener.said)
    app.close_vault()
    app = ipex_vaults('pre-xip')
    for exn in (opener, first_reply):
        worker = ipexing.SendIpexDoer(app.vault, exn.said)
        doing.Doist(doers=[worker], limit=1).do()
        record = app.vault.db.outbox.get((exn.said,))
        assert record.status == 'blocked' and record.attempts == 0
        assert 'Start a new exchange' in record.error
        with pytest.raises(kering.ValidationError, match='older message format'):
            ipexing.retry(app.vault, exn.said)
        assert app.hby.db.exns.get((exn.said,)).raw == exn.raw


def test_ipex_close_stops_inflight_delivery_and_reopen_resumes(
        ipex_vaults, ipex_mailbox, monkeypatch):
    from hio.core.http import clienting
    from keri.acdc import ipexing as native
    from keri.peer import exchanging
    from locksmith.core import ipexing

    sender, receiver = ipex_vaults('closing-sender'), ipex_vaults('closing-receiver')
    sh, rh = sender.hby.makeHab(name='sender'), receiver.hby.makeHab(name='receiver')
    exn, atc = native.apply(sh, rh.pre, 'Send', modifiers={'dp': [[]]})
    ipexing.submit(sender.vault, sh, exn, atc)
    record = sender.vault.db.outbox.get((exn.said,))
    record.attempts = 3
    sender.vault.db.outbox.pin((exn.said,), record)
    retained = exchanging.serializeMessage(sender.hby, exn.said)
    old_vault = sender.vault
    with monkeypatch.context() as patch:
        patch.setattr(sh, 'endsFor', lambda pre: {
            kering.Roles.controller: {rh.pre: {'http': 'http://127.0.0.1:9999'}}})
        patch.setattr(clienting.Client, 'reopen', lambda *a, **k: None)
        patch.setattr(clienting.Client, 'service', lambda *a, **k: None)
        for _ in range(20):
            sender.qtask.run()
        assert sender.vault.db.outbox.get((exn.said,)).status == 'sending'
        delivery = next(doer for doer in old_vault.ipex_outbox.doers
                        if isinstance(doer, ipexing.SendIpexDoer))
        sender.close_vault()
    assert old_vault.closed and not old_vault.db.opened
    assert not delivery.deeds and not old_vault.ipex_outbox.deeds
    with pytest.raises(ValueError, match='closed'):
        ipexing.submit(old_vault, sh, exn, atc)
    sender = ipex_vaults('closing-sender')
    sh = sender.hby.habByName('sender')
    assert sender.vault.db.outbox.get((exn.said,)).status == 'failed'
    assert not ipexing._due(sender.vault.db.outbox.get((exn.said,)), monotonic() + 10**10)
    ipexing.retry(sender.vault, exn.said)
    ipex_mailbox(sender, receiver, sh, exn, retained, queued=True)
    assert sender.vault.db.outbox.get((exn.said,)).attempts == 1
    assert receiver.vault.exc.complete(exn.said)
    assert exchanging.serializeMessage(sender.hby, exn.said) == retained


def test_ipex_outbox_is_scoped_to_vault_base(ipex_vaults):
    from keri.acdc import ipexing as native
    from locksmith.core import ipexing

    first, second = ipex_vaults('same-name', base='first'), ipex_vaults('same-name', base='second')
    one, two = first.hby.makeHab(name='sender'), second.hby.makeHab(name='sender')
    recipient = first.hby.makeHab(name='recipient')
    exn, atc = native.grant(one, recipient.pre, 'Grant without a credential')
    assert first.vault.db.path != second.vault.db.path
    with pytest.raises(ValueError, match='does not belong'):
        ipexing.submit(second.vault, one, exn, atc)
    ipexing.submit(first.vault, one, exn, atc)
    assert list(second.vault.db.outbox.getTopItemIter()) == []
    assert second.hby.habByPre(two.pre) is two
    first.close_vault()
    first = ipex_vaults('same-name', base='first')
    assert first.vault.db.outbox.get((exn.said,)).status == 'pending'
    assert list(second.vault.db.outbox.getTopItemIter()) == []


def test_ipex_retry_preserves_valid_sender_seal_after_rotation(ipex_vaults, ipex_mailbox):
    from keri.acdc import ipexing as native
    from keri.peer import exchanging
    from locksmith.core import ipexing

    sender, receiver = ipex_vaults('sealed-sender'), ipex_vaults('sealed-receiver')
    sh, rh = sender.hby.makeHab(name='sender'), receiver.hby.makeHab(name='receiver')
    exn, _ = native.apply(sh, rh.pre, 'Apply', modifiers={'dp': [[]]})
    # This extra authentication seal does not negotiate AX for the reply.
    signed = native._sign(sh, exn, anchor=True)
    ipexing.submit(sender.vault, sh, exn, signed[exn.size:])
    retained = exchanging.serializeMessage(sender.hby, exn.said)
    sh.rotate()
    sn = sh.kever.sn
    assert sh.pre not in receiver.hby.kevers
    ipex_mailbox(sender, receiver, sh, exn, retained, queued=True)
    assert receiver.hby.kevers[sh.pre].sn == sn
    assert receiver.vault.exc.complete(exn.said)
    assert sender.vault.db.outbox.get((exn.said,)).status == 'submitted'
    assert exchanging.serializeMessage(sender.hby, exn.said) == retained
    assert sh.kever.sn == sn


def test_vault_uses_one_app_owned_kram_policy(ipex_vaults):
    app = ipex_vaults('kram-policy')
    assert app.vault.kramer.enabled
    assert app.hby.db.kramCTYP.get('~').sl == 300000
    config = app.hby.cf.get()
    app.close_vault()
    reopened = ipex_vaults('kram-policy')
    assert reopened.hby.cf.get()['kram'] == config['kram']
    assert reopened.vault.kramer.enabled

@pytest.mark.real_routes
@pytest.mark.parametrize('finite_batches', [False, True])
def test_vault_listens_through_receiving_endpoints_and_replays_unparsed_mail(
        ipex_vaults, monkeypatch, finite_batches):
    """Receive over a real mailbox SSE stream and retain frames before advancing."""
    import socket

    from hio.core import http
    from keri.app import indirecting as kerindirecting
    from keri.app import storing
    from keri.app.httping import parseCesrHttpRequest
    from keri.db import openLMDB

    if finite_batches:
        # This operator closes the socket after its introduction response.
        service_reps = http.Server.serviceReps
        def close_after_intro(server):
            for address, response in server.reps.items():
                if server.reqs[address].method == 'PUT' and response.headers.get('connection') == 'close':
                    server.reqs[address].persisted = False
            service_reps(server)
        monkeypatch.setattr(http.Server, 'serviceReps', close_after_intro)

        def read_batch(endpoint, req, rep):
            query = parseCesrHttpRequest(req).payload['q']
            data = bytearray(b'retry: 5000\n\n')
            for topic, start in query['topics'].items():
                for index, _, message in endpoint.mbx.cloneTopicIter(query['i'] + topic, fn=start):
                    data.extend(f'id: {index}\nevent: {topic}\ndata: '.encode() + message + b'\n\n')
            rep.content_type = 'text/event-stream'
            rep.stream = iter((bytes(data),))
        monkeypatch.setattr(kerindirecting.HttpEnd, 'on_post', read_batch)

    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    with habbing.openHab(name='listen-mailbox', transferable=False, temp=True,
                         version=kering.Vrsn_2_0) as (mhby, mailbox), \
            habbing.openHab(name='listen-sender', temp=True,
                            version=kering.Vrsn_2_0) as (shby, sender), \
            openLMDB(cls=storing.Mailboxer, name='listen-mailbox') as mbx:
        mdoist = doing.Doist(doers=kerindirecting.setupWitness(
            mhby, alias='listen-mailbox', mbx=mbx, tcpPort=None, httpPort=port,
            version=kering.Vrsn_2_0), tock=0.03125)
        mdoist.enter()
        try:
            receiver = ipex_vaults('listen-receiver')
            rh = receiver.hby.makeHab(name='listener')
            witnessed = receiver.hby.makeHab(name='witnessed', wits=[mailbox.pre], toad=1)
            role = rh.makeEndRole(eid=mailbox.pre, role=kering.Roles.mailbox, allow=True)
            loc = mailbox.makeLocScheme(url=f'http://127.0.0.1:{port}', scheme='http')
            _deliver_ipex(receiver.vault, mailbox.replay(gvrsn=kering.Vrsn_2_0) + loc + role)
            parsing.Parser(kvy=eventing.Kevery(db=mhby.db, lax=False, local=False), framed=True,
                           version=kering.Vrsn_2_0).parse(
                ims=bytearray(rh.replay(gvrsn=kering.Vrsn_2_0)), local=False)
            assert rh.pre in mhby.kevers
            mbx.storeMsg(topic=f'{rh.pre}/credential',
                         msg=bytearray(sender.replay(gvrsn=kering.Vrsn_2_0)))

            def pollers(app, pre):
                return [poller for poller in app.vault.mbx.pollers
                        if (poller.pre, poller.mailbox) == (pre, mailbox.pre)]

            def run(app, done, timeout=15):
                deadline = monotonic() + timeout
                while not done() and monotonic() < deadline:
                    mdoist.recur()
                    app.qtask.run()
                    sleep(0.001)
                assert done(), [
                    (poller.pre, poller.done, poller.error, poller.retry_at,
                     [(len(doer.client.requests), doer.client.connector.connected,
                       doer.client.respondent.ended, doer.client.respondent.evented)
                      for doer in poller.doers if hasattr(doer, 'client')])
                    for poller in app.vault.mbx.pollers]

            # Crash after receiving but before parsing: the stored position must not move.
            with monkeypatch.context() as patch:
                patch.setattr(receiver.vault.mbx, 'processPollIter', lambda: iter(()))
                run(receiver, lambda: any(poller.msgs for poller in pollers(receiver, rh.pre)))
                assert receiver.hby.db.tops.get((rh.pre, mailbox.pre)) is None
                assert sender.pre not in receiver.hby.kevers
                receiver.close_vault()

            # Reopening replays the unparsed message, then takes the next one.
            receiver = ipex_vaults('listen-receiver')
            rh = receiver.hby.habByName('listener')
            rotation = SerderKERI(raw=bytes(sender.rotate()))
            mbx.storeMsg(topic=f'{rh.pre}/credential',
                         msg=bytearray(sender.replay(gvrsn=kering.Vrsn_2_0)))
            replayed = shby.makeHab(name='replayed')
            url = 'https://replayed.example'
            mbx.storeMsg(topic=f'{rh.pre}/replay', msg=replayed.replay(gvrsn=kering.Vrsn_2_0))
            mbx.storeMsg(topic=f'{rh.pre}/reply', msg=replayed.makeLocScheme(url=url, scheme='https'))
            run(receiver, lambda: sender.pre in receiver.hby.kevers
                and receiver.hby.kevers[sender.pre].serder.said == rotation.said
                and replayed.pre in receiver.hby.kevers
                and rh.fetchUrls(eid=replayed.pre, scheme='https').get('https') == url)
            cursors = receiver.hby.db.tops.get((rh.pre, mailbox.pre)).topics
            assert cursors['/credential'] == 1
            assert cursors['/replay'] == cursors['/reply'] == 0
            if finite_batches:
                run(receiver, lambda: pollers(receiver, rh.pre)[0].retry == 5000)
            # The mailbox is not this recipient's witness. A new read must
            # introduce its rotation without requiring any outbound IPEX.
            rh.rotate()
            run(receiver, lambda: mhby.kevers[rh.pre].sn == rh.kever.sn)
            mbx.storeMsg(topic=f'{rh.pre}/credential',
                         msg=bytearray(sender.replay(gvrsn=kering.Vrsn_2_0)))
            run(receiver, lambda: receiver.hby.db.tops.get((rh.pre, mailbox.pre)).topics['/credential'] == 2)
            if finite_batches:
                server = next(doer for doer in mdoist.doers if isinstance(doer, http.ServerDoer))
                mdoist.remove([server])  # Close the listener, including its open connections.
                with socket.socket() as probe:
                    assert probe.connect_ex(('127.0.0.1', port)) != 0
                unavailable_until = monotonic() + 8
                run(receiver, lambda: monotonic() >= unavailable_until)
                assert receiver.hby.db.tops.get((rh.pre, mailbox.pre)).topics['/credential'] == 2
                mbx.storeMsg(topic=f'{rh.pre}/credential',
                             msg=bytearray(sender.replay(gvrsn=kering.Vrsn_2_0)))
                restored = http.ServerDoer(server=kerindirecting.createHttpServer(
                    '', port, server.server.app))
                mdoist.extend([restored])
                assert restored.server.servant.ha[1] == port
                assert len(list(mbx.cloneTopicIter(f'{rh.pre}/credential'))) == 4
                run(receiver, lambda: receiver.hby.db.tops.get((rh.pre, mailbox.pre)).topics['/credential'] == 3,
                    timeout=40)
            # One poller per identifier and endpoint, from its mailbox role or witness list.
            assert len(pollers(receiver, rh.pre)) == 1
            assert len(pollers(receiver, witnessed.pre)) == 1
            cut = rh.makeEndRole(eid=mailbox.pre, role=kering.Roles.mailbox, allow=False)
            _deliver_ipex(receiver.vault, cut)
            run(receiver, lambda: not pollers(receiver, rh.pre))
            assert len(pollers(receiver, witnessed.pre)) == 1
            _deliver_ipex(receiver.vault, rh.makeEndRole(
                eid=mailbox.pre, role=kering.Roles.mailbox, allow=True))
            run(receiver, lambda: len(pollers(receiver, rh.pre)) == 1)
            witnessed = receiver.hby.habByName('witnessed')
            witnessed.rotate(cuts=[mailbox.pre], toad=0)
            run(receiver, lambda: not pollers(receiver, witnessed.pre))
        finally:
            mdoist.exit()


def test_mailbox_retains_unparsed_frames_across_reopen(ipex_vaults):
    from keri.acdc import ipexing as native
    from keri.core import Texter
    sender, receiver = ipex_vaults('raw-sender'), ipex_vaults('raw-receiver')
    sh, rh = sender.hby.makeHab(name='sender'), receiver.hby.makeHab(name='receiver')
    exn, atc = native.apply(sh, rh.pre, 'Saved mail', modifiers={'dp': [[]]})
    committed = []
    class Interrupted(BaseException):
        pass
    def commit(frame):
        assert bytes(frame) in [Texter(qb64=record.raw).raw
                               for _, record in receiver.vault.db.inbox.getTopItemIter()]
        committed.append(True)
        if len(committed) == 2:
            raise Interrupted()
    # The sender's KEL arrives first. Parsing must keep that order.
    for frame in (sh.replay(gvrsn=kering.Vrsn_2_0), exn.raw + atc):
        receiver.vault.mbx.messages.append((frame, lambda frame=frame: commit(frame)))
    process = receiver.vault.mbx.msgDo(tymth=lambda: 0.0)
    try:
        with pytest.raises(Interrupted):
            for _ in range(64):
                next(process)
    finally:
        process.close()
    assert committed == [True, True]
    assert len(list(receiver.vault.db.inbox.getTopItemIter())) == 2
    assert not receiver.vault.exc.complete(exn.said)
    receiver.close_vault()
    receiver = ipex_vaults('raw-receiver')
    for _ in range(64):
        receiver.qtask.run()
    assert receiver.vault.exc.complete(exn.said)
    assert receiver.vault.notifier.getNoteCnt() == 1
    assert list(receiver.vault.db.inbox.getTopItemIter()) == []


def test_mailbox_uses_persisted_sender_state_without_repeated_introduction(ipex_vaults):
    from keri.acdc import ipexing as native

    sender, receiver = ipex_vaults('known-sender'), ipex_vaults('known-recipient')
    sh, rh = sender.hby.makeHab(name='sender'), receiver.hby.makeHab(name='recipient')
    _deliver_ipex(receiver.vault, sh.replay(gvrsn=kering.Vrsn_2_0))
    assert receiver.hby.db.states.get(sh.pre) is not None
    receiver.close_vault()
    receiver = ipex_vaults('known-recipient')
    exn, atc = native.apply(sh, rh.pre, 'After restart', modifiers={'dp': [[]]})
    # The mailbox already delivered this sender's KEL before the restart.
    _deliver_ipex(receiver.vault, exn.raw + atc)
    assert receiver.vault.exc.complete(exn.said)
    assert receiver.vault.notifier.getNoteCnt() == 1
    receiver.close_vault()
    receiver = ipex_vaults('known-recipient')
    assert receiver.vault.exc.complete(exn.said)


@pytest.mark.parametrize('failure,paused', [(OSError('HTTP socket disconnected'), False),
                                           (ssl.SSLCertVerificationError('Invalid certificate'), True)])
def test_mailbox_http_child_failure_closes_and_yields_to_other_work(ipex_vaults, failure, paused):
    from locksmith.core.indirecting import Poller

    app = ipex_vaults('poller-failure')
    hab = app.hby.makeHab(name='recipient')
    poller = Poller(hab=hab, mailbox=hab.pre, topics=['/credential'])
    closed, progress = [], []

    def disconnected(tymth, tock=0, **kwa):
        try:
            yield tock
            raise failure
        finally:
            closed.append(True)

    def sibling(tymth, tock=0, **kwa):
        while True:
            progress.append(True)
            yield tock

    poller.doers = [doing.doify(disconnected)]
    doist = doing.Doist(doers=[poller, doing.doify(sibling)], tock=0.03125)
    doist.enter()
    try:
        for _ in range(8):
            doist.recur()
        assert poller.done and poller.error == str(failure) and poller.state.paused == paused
        assert (poller.retry_at > 0) == (not paused)
        assert closed == [True] and len(progress) > 2
    finally:
        doist.exit()


def test_mailbox_retries_outages_after_upgrade_and_reopen(ipex_vaults, monkeypatch):
    from locksmith.core import indirecting
    from locksmith.db.basing import ConnectionRecord

    app = ipex_vaults('poller-budget')
    hab = app.hby.makeHab(name='recipient')
    pre = hab.pre
    key = (pre, pre)
    now = 1000.0
    monkeypatch.setattr(indirecting.time, 'time', lambda: now)
    # An older wallet paused this route after four failures, with a retry timestamp.
    app.vault.db.connections.pin(key, ConnectionRecord(attempts=4, paused=True, retry_at=900, error='offline'))
    calls = []
    def unavailable(*args):
        calls.append(True)
        raise OSError('mailbox unavailable')
    monkeypatch.setattr(indirecting.agenting, 'httpClient', unavailable)
    for count, delay in enumerate((30, 60, 120, 120, 120), start=1):
        poller = indirecting.Poller(hab, pre, ['/credential'], db=app.vault.db)
        doing.Doist(tock=0.03125, limit=0.5).do(doers=[poller])
        state = app.vault.db.connections.get(key)
        assert not state.paused and state.attempts == len(calls) == count
        assert state.retry_at == now + delay
        now += delay
    app.close_vault()
    app = ipex_vaults('poller-budget')
    hab = app.hby.habByPre(pre)
    poller = indirecting.Poller(hab, pre, ['/credential'], db=app.vault.db)
    doing.Doist(tock=0.03125, limit=0.5).do(doers=[poller])
    assert len(calls) == 6
    app.vault.mbx.retry_receiving(pre)
    assert app.vault.db.connections.get((pre, pre)) == ConnectionRecord()
    poller = indirecting.Poller(hab, pre, ['/credential'], db=app.vault.db)
    doing.Doist(tock=0.03125, limit=0.5).do(doers=[poller])
    assert len(calls) == 7


def test_closing_a_pending_mailbox_read_does_not_count_as_failure(ipex_vaults, monkeypatch):
    from locksmith.core import indirecting

    app = ipex_vaults('poller-close')
    hab = app.hby.makeHab(name='recipient')
    pending = []
    def connect(*args):
        client = SimpleNamespace(requests=[], request=lambda **kw: pending.append(kw), responses=[])
        return client, doing.Doer()
    monkeypatch.setattr(indirecting.agenting, 'httpClient', connect)
    for _ in range(5):
        poller = indirecting.Poller(hab, hab.pre, ['/credential'], db=app.vault.db)
        doing.Doist(tock=0.03125, limit=0.5).do(doers=[poller])
    assert len(pending) == 5
    assert app.vault.db.connections.get((hab.pre, hab.pre)) is None


@pytest.mark.real_routes
def test_retry_connection_resumes_witness_only_reads(ipex_vaults, qapp):
    import asyncio
    from locksmith.db.basing import ConnectionRecord
    from locksmith.ui.vault.identifiers.view import ViewIdentifierDialog

    app = ipex_vaults('retry-witness')
    witness = app.hby.makeHab(name='witness', transferable=False)
    hab = app.hby.makeHab(name='recipient', wits=[witness.pre], toad=1)
    key = (hab.pre, witness.pre)
    app.vault.db.connections.pin(key, ConnectionRecord(error='Mailbox read failed (403)', paused=True))
    dialog = ViewIdentifierDialog('', app, hab.name)
    assert 'Polling paused' in dialog.connection_details.text()

    async def retry():
        dialog.retry_connection.click()
        await dialog._connection_task

    asyncio.run(retry())
    assert app.vault.db.connections.get(key) == ConnectionRecord()
    assert 'Polling paused' not in dialog.connection_details.text()
    dialog.reject()


@pytest.mark.real_routes
def test_mailbox_migration_preserves_control_topics_and_drain_deadline(ipex_vaults, monkeypatch):
    from locksmith.core import indirecting

    app = ipex_vaults('mailbox-migration')
    witness = app.hby.makeHab(name='old-witness', transferable=False)
    mailbox = app.hby.makeHab(name='new-mailbox')
    recipient = app.hby.makeHab(name='recipient', wits=[witness.pre], toad=1)
    now = 1000.0
    monkeypatch.setattr(indirecting.time, 'time', lambda: now)
    assert '/credential' in app.vault.mbx.receiving_topics(recipient)[witness.pre]
    app.hby.psr.parse(ims=bytearray(recipient.makeEndRole(eid=mailbox.pre, role=kering.Roles.mailbox)))
    assert app.hby.db.tops.get((recipient.pre, witness.pre)) is None
    topics = app.vault.mbx.receiving_topics(recipient)
    assert set(topics[mailbox.pre]) == {'/receipt', '/replay', '/reply', '/credential'}
    assert '/credential' in topics[witness.pre]  # The first unread message has no cursor.
    deadline = app.vault.db.mailboxMigrations.get((recipient.pre,)).until
    app.close_vault()
    app = ipex_vaults('mailbox-migration')
    recipient = app.hby.habByName('recipient')
    now = deadline + 1
    topics = app.vault.mbx.receiving_topics(recipient)
    assert '/credential' not in topics[witness.pre]
    assert {'/receipt', '/replay', '/delegate'} <= set(topics[witness.pre])
    assert set(topics[mailbox.pre]) == {'/receipt', '/replay', '/reply', '/credential'}
    app.hby.psr.parse(ims=bytearray(recipient.makeEndRole(
        eid=mailbox.pre, role=kering.Roles.mailbox, allow=False)))
    topics = app.vault.mbx.receiving_topics(recipient)
    assert mailbox.pre not in topics and '/credential' not in topics[witness.pre]
    assert app.vault.db.mailboxMigrations.get((recipient.pre,)).until == deadline


@pytest.mark.parametrize('outcome', ['malformed', 'forged', 'rejected', 'missing_keys'])
def test_mailbox_discards_frames_once_parsed(ipex_vaults, monkeypatch, outcome):
    from keri.acdc import ipexing as native

    sender, receiver = ipex_vaults('bounded-sender'), ipex_vaults('bounded-receiver')
    sh, rh = sender.hby.makeHab(name='sender'), receiver.hby.makeHab(name='receiver')
    if outcome != 'missing_keys':
        _deliver_ipex(receiver.vault, sh.replay(gvrsn=kering.Vrsn_2_0))
    exn, atc = native.apply(sh, rh.pre, 'Mail', modifiers={'dp': [[]]})
    raw = bytes(exn.raw + atc)
    if outcome == 'malformed':
        raw = b'junk'
    elif outcome == 'forged':
        raw = raw.replace(sh.sign(exn.raw)[0].qb64b, sh.sign(b'forged')[0].qb64b)
    elif outcome == 'rejected':
        monkeypatch.setattr(receiver.vault.exc.routes['/ipex/apply'], 'verify', lambda **kwa: False)
    _deliver_ipex(receiver.vault, raw)
    assert list(receiver.vault.db.inbox.getTopItemIter()) == []
    assert not receiver.vault.exc.complete(exn.said)


@pytest.mark.parametrize('status,content_type,paused', [(403, 'text/event-stream', True),
                                                       (503, 'text/event-stream', False),
                                                       (200, 'text/html', True)])
def test_mailbox_read_failure_survives_reconnect(ipex_vaults, monkeypatch, status, content_type, paused):
    from collections import deque
    from types import SimpleNamespace
    from hio.core.http import clienting
    from locksmith.core import indirecting

    app = ipex_vaults(f'sse-error-{status}')
    hab = app.hby.makeHab(name='recipient')
    monkeypatch.setattr(indirecting, 'RETRY_DELAYS', (0.0, 0.0, 0.0))
    calls = []
    def connect(*args):
        calls.append(True)
        respondent = clienting.Respondent(msg=bytearray(
            f'HTTP/1.1 {status} Test\r\nContent-Type: {content_type}\r\nContent-Length: 0\r\n\r\n'.encode()))
        respondent.parse()
        client = SimpleNamespace(respondent=respondent, requests=[], events=deque())
        return client, doing.Doer()
    monkeypatch.setattr(indirecting.agenting, 'httpClient', connect)
    monkeypatch.setattr(indirecting.httping, 'createCESRRequest', lambda *a, **kw: None)
    for _ in range(6):
        poller = indirecting.Poller(hab, hab.pre, ['/credential'], db=app.vault.db)
        poller.introduced = hab.kever.lastEst
        doing.Doist(tock=0.03125, limit=1).do(doers=[poller])
    state = app.vault.db.connections.get((hab.pre, hab.pre))
    assert state.paused == paused and not poller.connected
    assert state.attempts == len(calls) == (1 if paused else 6)
