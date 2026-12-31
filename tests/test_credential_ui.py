from contextlib import ExitStack
from pathlib import Path
import json
import sys
from time import monotonic
from types import MethodType, SimpleNamespace
import pytest
from PySide6.QtCore import QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QCheckBox, QFileDialog, QLabel, QMessageBox, QWidget
from hio.base import doing
from keri import kering
from keri.acdc import Registrar, Regery, acdcmap, ipexing as native_ipexing
from keri.app import habbing, notifying, organizing
from keri.core import Noncer, messagize, parsing, scheming, SerderACDC, SerderKERI
from keri.peer import exchanging

from locksmith.core import ipexing
from test_keri_v2_compat import ipex_mailbox as ipex_mailbox, ipex_vaults as ipex_vaults
from test_registries import service as registry_service, _advance, _anchor
from locksmith.core.credentialing import IssueCredentialDoer
from locksmith.core.signals import DoerSignalBridge
from locksmith.db.basing import GrantReceipt, IpexSubmission, IssuedCredential, LocksmithBaser
from locksmith.ui.vault.credentials.activity import CredentialActivityPage
from locksmith.ui.vault.credentials.issued.grant import GrantCredentialDialog
from locksmith.ui.vault.credentials.issued.issue import EdgeOperatorField, IssueCredentialDialog
from locksmith.ui.vault.credentials.issued.list import IssuedCredentialsListPage
from locksmith.ui.vault.credentials.issued.view import ViewIssuedCredentialDialog
from locksmith.ui.vault.credentials.received.accept import AcceptCredentialDialog
from locksmith.ui.vault.credentials.received.accept_grant import AcceptGrantDialog
from locksmith.ui.vault.credentials.received.delete import DeleteReceivedCredentialDialog
from locksmith.ui.vault.credentials.received.list import ReceivedCredentialsListPage
from locksmith.ui.vault.credentials.schema.add import AddSchemaDialog
from locksmith.ui.vault.credentials.schema.list import SchemaListPage
from locksmith.ui.vault.notifications.list import NotificationsListPage
from locksmith.ui.vault.page import VaultPage
from locksmith.ui.vault.remotes.add import AddRemoteIdentifierDialog
from locksmith.ui.toolkit.widgets.fields import FloatingLabelLineEdit


def _wait_for(predicate):
    deadline = monotonic() + 1.5
    while not predicate() and monotonic() < deadline:
        QTest.qWait(10)
    assert predicate()


def test_table_row_actions_support_keyboard_navigation(qapp):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from locksmith.ui.toolkit.tables import PaginatedTableWidget

    table = PaginatedTableWidget(columns=['Credential', 'Actions'], row_actions=['Grant'])
    row = {'Credential': 'SEDI IAR'}
    table.set_static_data([row])
    selected = []
    table.row_action_triggered.connect(lambda data, action: selected.append((data, action)))
    table.show()
    table.table.setFocus()
    qapp.processEvents()
    try:
        QTest.keyClick(table.table, Qt.Key.Key_Tab)
        button = qapp.focusWidget()
        assert button.accessibleName() == 'Row actions'
        QTest.keyClick(button, Qt.Key.Key_Space)
        assert button.menu.isVisible()
        QTest.keyClick(button.menu, Qt.Key.Key_Down)
        QTest.keyClick(button.menu, Qt.Key.Key_Return)
        assert selected == [(row, 'Grant')]
    finally:
        table.close()


def test_dialog_refits_wrapped_text_after_scrolling(qapp):
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QStyleFactory
    from locksmith.ui.toolkit.widgets.dialogs import LocksmithDialog

    line = 'A line that fits the full viewport.'
    text = '\n'.join([line] * 3)
    label = QLabel(text)
    label.setWordWrap(True)
    label.setStyleSheet('font-size: 16px;')
    dialog = LocksmithDialog(content=label, show_close_button=False, show_title_divider=False)
    style = QStyleFactory.create('Windows')
    style.setParent(dialog)
    dialog.scroll_area.setStyle(style)
    dialog.scroll_area.verticalScrollBar().setStyle(style)
    label.ensurePolished()
    margins = dialog.content_layout.contentsMargins()
    width = label.fontMetrics().horizontalAdvance(line) + margins.left() + margins.right() + 1
    long_text = '\n'.join([text] * 100)
    dialog.open()
    label.setText(long_text)
    dialog.setFixedSize(width, label.fontMetrics().height())
    qapp.processEvents()
    assert dialog.scroll_area.verticalScrollBar().maximum() > 0

    # Each line fits at full width but wraps when the old scrollbar consumes space.
    label.setText(text)
    dialog.fit_content(width)
    qapp.processEvents()
    assert dialog.scroll_area.verticalScrollBar().maximum() == 0
    assert dialog.scroll_area.viewport().width() == dialog.scroll_area.maximumViewportSize().width()

    label.setText(long_text)
    dialog.fit_content(width)
    qapp.processEvents()
    assert dialog.scroll_area.verticalScrollBarPolicy() == Qt.ScrollBarPolicy.ScrollBarAsNeeded
    assert dialog.scroll_area.verticalScrollBar().maximum() > 0
    dialog.close()


@pytest.fixture
def wallet(qapp, mailbox_routes):
    with ExitStack() as contexts:
        def create(name):
            hby = contexts.enter_context(habbing.openHby(name=name, temp=True, version=kering.Vrsn_2_0))
            mailbox_routes(hby)
            rgy = Regery(hby=hby, name=name, temp=True)
            contexts.callback(rgy.close)
            db = LocksmithBaser(name=name, temp=True)
            contexts.callback(db.close)
            notifier = notifying.Notifier(hby=hby, noter=notifying.Noter(name=name, temp=True))
            contexts.callback(notifier.noter.close)
            signals = DoerSignalBridge()
            exc = exchanging.Exchanger(hby=hby, handlers=[])
            hby.kvy.exc = exc
            queued = []
            vault = SimpleNamespace(hby=hby, rgy=rgy, db=db, org=organizing.Organizer(hby=hby),
                                    exc=exc, signals=signals, notifier=notifier, extend=queued.extend, doers=queued, kvy=hby.kvy)
            vault.auxiliary = ipexing.load_handlers(vault)
            vault.mbx = SimpleNamespace(parser=parsing.Parser(kvy=hby.kvy, exc=exc, version=kering.Vrsn_2_0))
            app = SimpleNamespace(hby=hby, vault=vault, queued=queued)
            return app
        yield create
        for widget in list(qapp.topLevelWidgets()):
            widget.close()
            widget.deleteLater()
        qapp.processEvents()


def schema(require_issuee=True, *, composed=False):
    fields = {key: {'type': 'string'} for key in ('v', 't', 'd', 'i', 'rd', 's')}
    fields['a'] = {'type': 'object', 'properties': {
        'd': {'type': 'string'}, 'i': {'type': 'string'}, 'dt': {'type': 'string'},
        'nickname': {'type': 'string', 'description': 'Nickname'},
    }, 'required': ['d', 'i', 'dt', 'nickname'], 'additionalProperties': False}
    if not require_issuee:
        fields['a']['required'].remove('i')
    required = list(fields)
    if composed:
        fields['u'] = {'type': 'string'}
        fields['a'] = {'oneOf': [{'type': 'string'}, fields['a']]}
    return scheming.Schemer(sed={
        '$id': '', '$schema': 'https://json-schema.org/draft/2020-12/schema',
        'version': '1.0.0',
        'title': 'Native Credential', 'type': 'object', 'properties': fields,
        'required': required, 'additionalProperties': False,
    })


def issue(app, hab, recipient, authentication='registry', rules=None):
    schemer = schema(require_issuee=recipient is not None, composed=True)
    if authentication != 'registry':
        sad = schemer.sed
        sad['$id'] = ''
        sad['properties'].pop('rd')
        sad['required'].remove('rd')
        schemer = scheming.Schemer(sed=sad)
    if rules is not None:
        sad = schemer.sed
        sad['$id'] = ''
        sad['properties']['r'] = {'type': ['object', 'string']}
        schemer = scheming.Schemer(sed=sad)
    app.hby.db.schema.pin(keys=(schemer.said,), val=schemer)
    app.vault.db.issuers.pin(keys=(schemer.said,), val=hab.pre)
    if authentication != 'registry':
        before = {said for (said,), _ in app.vault.db.issued.getTopItemIter()}
        doer = IssueCredentialDoer(app, schemer.said, recipient, {'nickname': 'Alice'},
                                  authentication=authentication, rules=rules)
        doing.Doist(doers=[doer], limit=1.0, tock=0.03125).do()
        record, = [record for (said,), record in app.vault.db.issued.getTopItemIter() if said not in before]
        acdc = SerderACDC(raw=record.raw.encode())
        return acdc, record.stream.encode(), schemer
    registrar = Registrar(rgy=app.vault.rgy)
    reg = registrar.makeRegistry(name=f'credential-{len(app.vault.rgy.regs)}', prefix=hab.pre)
    def anchor(event):
        hab.interact(data=[{'i': reg.regk, 's': event.sad['n'], 'd': event.said}], gvrsn=kering.Vrsn_2_0)
        assert reg.anchorMsg(event.said)
    anchor(app.vault.rgy.store.event(reg.regk))
    acdc = acdcmap(israid=hab.pre, regid=reg.regk, schema=schemer.said,
                   attribute={'d': '', 'dt': '2026-09-09T00:00:00Z', 'nickname': 'Alice'}, iseaid=recipient,
                   rule=rules)
    schemer.verify(raw=acdc.raw)
    blinder, update = registrar.issue(reg, acdc)
    anchor(update)
    app.vault.db.issued.pin(keys=(acdc.said,), val=IssuedCredential(acdc.raw.decode(), blinder.qb64, update.said))
    proof = messagize(serder=acdc, bonds=[blinder.data], framed=False, gvrsn=kering.Vrsn_2_0)
    return acdc, proof, schemer


@pytest.mark.parametrize('kind', ['contact', 'schema'])
def test_file_selection_returns_before_choice_and_closes_with_owner(wallet, tmp_path, kind):
    app = wallet(f'{kind}-picker')
    if kind == 'contact':
        hab = app.hby.makeHab(name='contact')
        source = tmp_path / 'contact.cesr'
        source.write_bytes(hab.msgOwnInception())
        dialog = AddRemoteIdentifierDialog(app)
        field, expected = dialog.prefix_field, hab.pre
    else:
        schemer = schema()
        source = tmp_path / 'schema.json'
        source.write_bytes(schemer.raw)
        dialog = AddSchemaDialog(app)
        field, expected = dialog.said_field, schemer.said
    dialog.file_radio.setChecked(True)
    dialog.show()

    # Close a blocking picker so a regression fails instead of hanging the suite.
    timed_out = []
    def cancel_blocking_picker():
        timed_out.append(True)
        for picker in dialog.findChildren(QFileDialog):
            picker.reject()
    watchdog = QTimer()
    watchdog.setSingleShot(True)
    watchdog.timeout.connect(cancel_blocking_picker)
    watchdog.start(1000)
    try:
        dialog.browse_button.click()
    finally:
        watchdog.stop()
    assert not timed_out, 'Browse waited for a file choice before returning'
    picker, = dialog.findChildren(QFileDialog)
    assert picker.isVisible()
    picker.selectFile(str(source))
    picker.accept()
    assert Path(dialog.file_path_field.text()) == source
    assert field.text() == expected

    dialog.browse_button.click()
    picker.reject()
    assert Path(dialog.file_path_field.text()) == source
    assert field.text() == expected
    dialog.browse_button.click()
    assert picker.isVisible()
    dialog.close()
    assert not picker.isVisible()
    assert field.text() == expected
    assert app.queued == []


def test_schema_selection_does_not_create_registry_or_request_witness_auth(wallet, tmp_path):
    app = wallet('schema-ui')
    hab = app.hby.makeHab(name='issuer')
    schemer = schema()
    source = tmp_path / 'native.json'
    source.write_bytes(schemer.raw)
    dialog = AddSchemaDialog(app=app)
    dialog.file_radio.setChecked(True)
    dialog.file_path_field.setText(str(source))
    assert not dialog.said_field.text()
    dialog.enable_issuance_checkbox.setChecked(True)
    dialog.issuer_dropdown.setCurrentIndex(1)
    dialog._on_load()
    assert len(app.queued) == 1
    assert dialog.load_button.text() == 'Loading...'
    doing.Doist(doers=app.queued, limit=1.0, tock=0.03125).do()
    assert app.vault.db.issuers.get(keys=(schemer.said,)) == hab.pre
    assert app.vault.rgy.regs == {}
    assert app.hby.db.schema.get(keys=(schemer.said,)).said == schemer.said

    # A request can change while its schema is loading. Do not enable issuance
    # or import that schema after the request has been answered.
    applicant = app.hby.makeHab(name='applicant')
    requested = schema(composed=True)
    request, atc = native_ipexing.apply(applicant, hab.pre, '',
                                       modifiers={'dp': [[[requested.said, '/', []]]]})
    app.vault.mbx.parser.parse(ims=bytearray(request.raw + atc), version=kering.Vrsn_2_0)
    request_said = request.said
    setup = AddSchemaDialog(app=app, request_said=request_said)
    source.write_bytes(requested.raw)
    setup.file_radio.setChecked(True)
    setup.file_path_field.setText(str(source))
    app.queued.clear()
    setup.load_button.click()
    ipexing.respond(app.vault, request_said, 'Spurn')
    doing.Doist(doers=app.queued, limit=1.0, tock=0.03125).do()
    assert 'no longer available' in setup.error_label.text()
    assert app.hby.db.schema.get((requested.said,)) is None
    assert app.vault.db.issuers.get((requested.said,)) is None


@pytest.mark.parametrize('nonces', [False, True])
@pytest.mark.parametrize('attribute_union', [False, True])
def test_issue_form_uses_selected_issuer_and_attribute_schema(wallet, qapp, nonces, attribute_union):
    app = wallet('issue-ui')
    issuer = app.hby.makeHab(name='issuer')
    recipient = app.hby.makeHab(name='recipient')
    sad = schema().sed
    sad['$id'] = ''
    if nonces:
        sad['properties']['u'] = {'type': 'string'}
        sad['required'].append('u')
        sad['properties']['a']['properties']['u'] = {'type': 'string'}
        sad['properties']['a']['required'].append('u')
    if attribute_union:
        sad['properties']['a'] = {'oneOf': [{'type': 'string'}, sad['properties']['a']]}
    schemer = scheming.Schemer(sed=sad)
    app.hby.db.schema.pin(keys=(schemer.said,), val=schemer)
    app.vault.db.issuers.pin(keys=(schemer.said,), val=issuer.pre)
    dialog = IssueCredentialDialog(app=app)
    assert dialog.schema_dropdown.count() == 2
    dialog.schema_dropdown.setCurrentIndex(1)
    assert app.queued == []
    assert app.vault.rgy.regs == {}
    dialog.local_radio.setChecked(True)
    recipient_index = next(index for index in range(dialog.recipient_dropdown.count())
                           if dialog.recipient_dropdown.itemData(index) == recipient.pre)
    dialog.recipient_dropdown.setCurrentIndex(recipient_index)
    dialog._dynamic_field_widgets['nickname']['widget'].setText('Alice')
    events = []
    app.vault.signals.doer_event.connect(lambda name, event, data: events.append((event, data)))
    dialog._on_issue()
    assert len(app.queued) == 1
    doing.Doist(doers=app.queued, limit=1.0, tock=0.03125).do()
    assert events[-1][0] == 'credential_issued', events
    ((_,), record), = app.vault.db.issued.getTopItemIter()
    acdc = SerderACDC(raw=record.raw.encode())
    assert acdc.pvrsn == kering.Vrsn_2_0
    assert acdc.sad['i'] == issuer.pre
    assert acdc.iseaid == recipient.pre
    assert schemer.verify(raw=acdc.raw)

    if nonces:
        assert Noncer(qb64=acdc.sad['u']).qb64 == acdc.sad['u']
        assert Noncer(qb64=acdc.sad['a']['u']).qb64 == acdc.sad['a']['u']
        assert acdc.sad['u'] != acdc.sad['a']['u']
    else:
        assert 'u' not in acdc.sad
        assert 'u' not in acdc.sad['a']

    details = ViewIssuedCredentialDialog('', app, acdc.said)
    details.show()
    qapp.processEvents()
    labels = {label.text() for label in details.findChildren(QLabel) if label.isVisibleTo(details)}
    assert acdc.sad['a']['nickname'] in labels
    if nonces:
        assert acdc.sad['a']['u'] not in labels
    assert json.loads(details.content_field.toPlainText()) == acdc.sad



@pytest.mark.parametrize('origin', ['direct', 'open_request', 'expired_request'])
def test_resume_issuance_reviews_original_credential_after_native_update(wallet, monkeypatch, origin):
    from datetime import timedelta
    from keri.core import kraming
    from keri.help import helping

    app = wallet('resume-issuance-ui')
    issuer, holder = [app.hby.makeHab(name=name) for name in ('issuer', 'holder')]
    schemer = schema(composed=True)
    app.hby.db.schema.pin((schemer.said,), schemer)
    app.vault.db.issuers.pin((schemer.said,), issuer.pre)
    if origin == 'expired_request':
        app.hby.cf.put({'kram': {'enabled': True, 'caches': {
            '~': (10000, 300000, 3600000, 86400000, 300000, 3600000, 86400000)}}})
        app.vault.kvy.kramer = kraming.Kramer(db=app.hby.db, cf=app.hby.cf)
    request = ipexing.start(app.vault, holder, issuer.pre, 'Apply', schema=schemer.said) if origin != 'direct' else None
    parent = QWidget()
    parent.app = app
    original = Registrar.issue

    def interrupt_after_update(*args, **kwargs):
        original(*args, **kwargs)
        raise OSError('interrupted after TEL staging')

    with monkeypatch.context() as patch:
        patch.setattr(Registrar, 'issue', interrupt_after_update)
        doer = IssueCredentialDoer(app, schemer.said, holder.pre, {'nickname': 'Alice'}, request_said=request)
        doing.Doist(doers=[doer], limit=1.0, tock=0.03125).do()
    (_, pending), = app.vault.db.pending_issuances.getTopItemIter()
    acdc = SerderACDC(raw=pending.raw.encode())
    assert not list(app.vault.db.issued.getTopItemIter())
    inventory = IssuedCredentialsListPage(parent)
    inventory.set_vault_name(app.hby.name)
    row, = inventory.table._static_data
    assert row['SAID'] == acdc.said and row['_actions'] == ['Resume issuance']
    if origin == 'expired_request':
        apply = app.hby.db.exns.get((request,))
        lifetime = app.hby.db.kramCTYP.get('~').xl
        expired = helping.fromIso8601(apply.stamp) + timedelta(milliseconds=lifetime + 1)
        monkeypatch.setattr(helping, 'nowUTC', lambda: expired)
        assert ipexing.expiry_error(app.vault, apply)
    if origin == 'open_request':
        dialog = IssueCredentialDialog(app, parent, request_said=request)
    else:
        inventory._on_row_action(row, 'Resume issuance')
        dialog = parent.findChild(IssueCredentialDialog)
    assert dialog.issue_button.text() == 'Resume issuance'
    assert 'Alice' in [label.text() for label in dialog.findChildren(QLabel)]
    assert not dialog.schema_dropdown.isEnabled() and not dialog.authentication_dropdown.isEnabled()
    app.vault.db.issuers.pin((schemer.said,), holder.pre)
    dialog.issue_button.click()
    assert 'original issuer' in dialog.error_label.text() and not app.queued
    app.vault.db.issuers.pin((schemer.said,), issuer.pre)
    dialog.issue_button.click()
    doing.Doist(doers=app.queued, limit=1.0, tock=0.03125).do()
    ((said,), record), = app.vault.db.issued.getTopItemIter()
    assert said == acdc.said and record.raw == pending.raw
    assert issuer.kever.sn == 2 and list(app.vault.rgy.regs) == [acdc.sad['rd']]
    assert not list(app.vault.db.pending_issuances.getTopItemIter())
    if origin == 'expired_request':
        assert app.hby.db.erpy.get((request,)) is None
        assert not ipexing.responses(app.vault, apply)
        assert [said for (said,), _ in app.vault.db.outbox.getTopItemIter()] == [request]
    elif origin == 'open_request':
        offer = ipexing.respond(app.vault, request, 'Offer', credential_said=said)
        assert app.hby.db.exns.get((offer,)).sad['a']['o'] == [said]


def test_issue_form_issues_aggregate_blocks_with_selected_subject(wallet, qapp):
    from locksmith.core import credentialing

    app = wallet('aggregate-issue')
    issuer, recipient = app.hby.makeHab(name='issuer'), app.hby.makeHab(name='recipient')
    source_acdc, _, _ = issue(app, issuer, recipient.pre)
    source = source_acdc.said
    schemer = scheming.Schemer(raw=(Path(__file__).parents[1] /
                                   'assets/schemas/sedi/age.json').read_bytes())
    app.hby.db.schema.pin((schemer.said,), schemer)
    app.vault.db.issuers.pin((schemer.said,), issuer.pre)
    dialog = IssueCredentialDialog(app)
    dialog.schema_dropdown.setCurrentIndex(dialog.schema_dropdown.combo_box.findData(schemer.said))
    dialog.local_radio.setChecked(True)
    dialog.recipient_dropdown.setCurrentIndex(dialog.recipient_dropdown.combo_box.findData(recipient.pre))
    subject = dialog._dynamic_field_widgets['0']['widget']
    assert 'i' not in subject.fields
    claims = {'over18': True, 'over21': False}
    for info in dialog._dynamic_field_widgets.values():
        for name, (widget, _) in info['widget'].fields.items():
            if name in claims:
                widget.setChecked(claims[name])
    edges, _ = dialog._edge_widget
    core = edges.fields['coreIdentity'][0]
    selector = core.fields['n'][0]
    selector.setCurrentIndex(selector.combo_box.findData(source))
    operators = core.fields['o'][0]
    _select_item(operators.rows[0][1], 'E1E')
    for value in ('DI1I', 'NI2I'):
        operators.add_button.click()
        _select_item(operators.rows[-1][1], value)
    events = []
    app.vault.signals.doer_event.connect(lambda name, event, data: events.append((event, data)))
    dialog._on_issue()
    doing.Doist(doers=app.queued, limit=1.0, tock=0.03125).do()
    assert events[-1][0] == 'credential_issued', events
    view = credentialing.credential(app.vault, events[-1][1]['credential_said'])
    acdc = SerderACDC(raw=view['proof'])
    assert acdc.iseaid == recipient.pre
    assert schemer.verify(raw=acdc.raw)
    blocks = acdc.sad['A'][1:]
    assert len({block['u'] for block in blocks}) == len(blocks)
    for name, value in claims.items():
        assert next(block for block in blocks if name in block)[name] is value
    assert acdc.sad['e']['coreIdentity']['n'] == source
    assert acdc.sad['e']['coreIdentity']['o'] == ['E1E', 'DI1I', 'NI2I']
    assert acdc.sad['r']['l'] == ''
    assert view['status']['et'] == 'issued'

    def assert_claims(view):
        for name, value in claims.items():
            labels = [label for label in view.findChildren(QLabel)
                      if label.text().lower().startswith(name) and label.isVisibleTo(view)]
            assert len(labels) == 1, f'Expected one visible {name} field'
            texts = {label.text() for label in labels[0].parentWidget().findChildren(QLabel)
                     if label.isVisibleTo(view)}
            assert texts == {labels[0].text(), 'Yes' if value else 'No'}, f'Wrong value displayed for {name}'
        texts = {label.text() for label in view.findChildren(QLabel)}
        assert acdc.sad['A'][0] not in texts
        assert all(block['d'] not in texts and block['u'] not in texts for block in acdc.sad['A'][1:])

    request = ipexing.start(app.vault, recipient, issuer.pre, 'Apply', schema=schemer.said)
    assert 'preg' not in app.hby.db.exns.get((request,)).sad['a']
    parent = QWidget()
    parent.app = app
    activity = CredentialActivityPage(parent)
    activity.set_vault_name('aggregate-issue')
    _wait_for(lambda: activity._rows)
    row = next(row for row in activity._rows if row['root'] == request and row['_actions'])
    activity._on_row_action(row, 'Review')
    offer = activity._response_dialog
    _wait_for(lambda: offer.credential.isEnabled() and offer.credential.findData(acdc.said) >= 0)
    offer.credential.setCurrentIndex(offer.credential.findData(acdc.said))
    assert offer._disclosure_selection is None
    assert offer.disclosure_choices.isHidden()
    assert 'complete credential' in offer.explanation.text().lower()
    offer.credential_details.toggle_button.click()
    qapp.processEvents()
    assert_claims(offer)
    offer.close()

    details = ViewIssuedCredentialDialog('', app, acdc.said)
    details.show()
    qapp.processEvents()
    assert details.recipient_field.text() == recipient.name
    assert_claims(details)

    grant, atc = ipexing.grant(app.vault, issuer, acdc.said, recipient.pre)
    ipexing.prepare(app.vault, issuer, grant, atc)
    review = AcceptGrantDialog(app, QWidget(), grant.said)
    review.show()
    qapp.processEvents()
    labels = {label.text() for label in review.findChildren(QLabel) if label.isVisibleTo(review)}
    assert any(f'Credential subject: {recipient.name}' in label for label in labels)
    assert_claims(review)
    ipexing.admit(app.vault, recipient, grant.said)
    received = ViewIssuedCredentialDialog('', app, acdc.said, received=True)
    received.show()
    qapp.processEvents()
    assert received.recipient_field.text() == recipient.name
    assert_claims(received)
    assert credentialing.credential(app.vault, acdc.said, received=True)['held']


def test_issuance_respects_schema_constants_and_selected_subject(wallet):
    from locksmith.core import credentialing

    app = wallet('constant-issue')
    issuer, recipient = app.hby.makeHab(name='issuer'), app.hby.makeHab(name='recipient')
    sad = schema().sed
    sad['$id'] = ''
    sad['properties']['a']['properties']['dt']['const'] = '2026-01-01T00:00:00Z'
    sad['properties']['a']['properties']['i']['const'] = recipient.pre
    schemer = scheming.Schemer(sed=sad)
    app.hby.db.schema.pin((schemer.said,), schemer)
    app.vault.db.issuers.pin((schemer.said,), issuer.pre)
    events = []
    app.vault.signals.doer_event.connect(lambda name, event, data: events.append((event, data)))
    for target in (recipient, issuer):
        doer = IssueCredentialDoer(app, schemer.said, target.pre, {'nickname': 'Demo'})
        doing.Doist(doers=[doer], limit=1.0, tock=0.03125).do()
    assert [event for event, _ in events] == ['credential_issued', 'credential_issuance_failed']
    view, = credentialing.credentials(app.vault, received=False)
    assert view['sad']['a']['dt'] == '2026-01-01T00:00:00Z'
    assert view['sad']['a']['i'] == recipient.pre
    assert 'selected recipient' in events[-1][1]['error'] or 'constant' in events[-1][1]['error']


def _select_item(selector, value):
    index = selector.combo_box.findData(value)
    assert index > 0
    selector.setCurrentIndex(index)


@pytest.mark.parametrize('kind, choices', [('leaf', ['I2I', 'NI2I', 'DI2I', 'E1E', 'I1I', 'DI1I']),
                                         ('group', ['AND', 'OR'])])
def test_operator_choices_require_explicit_selection_and_optional_omission(qapp, kind, choices):
    field = IssueCredentialDialog._field_definition('o', {'type': 'string'}, True)
    field['operator_kind'] = kind
    widget = EdgeOperatorField(field)
    assert [widget.selector.itemData(i) for i in range(1, widget.selector.count())] == choices
    with pytest.raises(ValueError, match='required'):
        widget.value()
    _select_item(widget.selector, choices[-1])
    assert widget.value() == choices[-1]
    widget.selector.setCurrentIndex(0)
    field['required'] = False
    assert widget.value() is None
    widget.close()


def test_operator_sequence_preserves_order_and_schema_constraints(qapp):
    definition = {'type': 'array', 'minItems': 2, 'maxItems': 2,
                  'items': {'type': 'string', 'enum': ['I2I', 'E1E']}}
    field = IssueCredentialDialog._field_definition('o', definition, False)
    field['operator_kind'] = 'leaf'
    widget = EdgeOperatorField(field)
    assert widget.value() is None
    assert widget.rows[0][1].combo_box.findData('NOT') == -1
    assert widget.rows[0][1].combo_box.findData('DI2I') == -1
    _select_item(widget.rows[0][1], 'E1E')
    with pytest.raises(ValueError, match='schema'):
        widget.value()
    widget.add_button.click()
    with pytest.raises(ValueError, match='empty row'):
        widget.value()
    _select_item(widget.rows[1][1], 'I2I')
    assert widget.value() == ['E1E', 'I2I']
    assert not widget.add_button.isEnabled()
    widget.remove_row(widget.rows[0][0])
    assert widget.rows[0][1].currentData() == 'I2I'
    assert widget.add_button.isEnabled()
    widget.close()


def test_required_empty_sequence_needs_explicit_action(qapp):
    field = IssueCredentialDialog._field_definition('o', {'type': 'array', 'maxItems': 0}, True)
    field['operator_kind'] = 'leaf'
    widget = EdgeOperatorField(field)
    with pytest.raises(ValueError, match='required'):
        widget.value()
    widget.remove_row(widget.rows[0][0])
    assert widget.value() == []
    field['required'] = False
    assert widget.value() is None
    widget.close()


@pytest.mark.parametrize('schema, choice', [
    ({'type': 'string', 'enum': ['E1E', 'NOT']}, 'E1E'),
    ({'type': 'array', 'enum': [['E1E', 'I2I'], ['NOT']]}, ['E1E', 'I2I']),
    ({'type': 'array', 'items': {'const': 'E1E'}, 'minItems': 1}, ['E1E']),
])
def test_operator_schema_choices_retain_enum_and_item_const(qapp, schema, choice):
    field = IssueCredentialDialog._field_definition('o', schema, True)
    field['operator_kind'] = 'leaf'
    widget = EdgeOperatorField(field)
    selector = widget.rows[0][1] if widget.sequence else widget.selector
    assert selector.count() == 2
    _select_item(selector, choice[0] if widget.sequence else choice)
    assert widget.value() == choice
    widget.close()


def test_issue_form_scopes_operators_to_edges_and_preserves_constants(wallet):
    app = wallet('operator-form')
    dialog = IssueCredentialDialog(app)
    leaf = {'type': 'object', 'properties': {
        'n': {'type': 'string', 'const': 'credential'}, 'o': {'type': 'string'},
    }, 'required': ['n']}
    definition = {'type': 'object', 'properties': {
        'first': leaf, 'group': {'type': 'object', 'properties': {
            'o': {'type': 'string'}, 'second': leaf,
        }, 'required': ['o', 'second']},
        'fixed': {'type': 'object', 'properties': {
            'n': {'const': 'credential'}, 'o': {'type': 'array', 'const': ['E1E', 'I2I']},
        }, 'required': ['n', 'o']},
    }, 'required': ['first', 'group', 'fixed']}
    field = dialog._field_definition('e', definition, True)
    field.update(section='e', edge=True)
    widget = dialog._create_field_widget(field)
    group = widget.fields['group'][0]
    _select_item(group.fields['o'][0].selector, 'OR')
    value = dialog._get_field_value(widget, field)
    assert 'o' not in value['first']
    assert value['group'] == {'o': 'OR', 'second': {'n': 'credential'}}
    assert value['fixed']['o'] == ['E1E', 'I2I']
    assert scheming.JSONSchema().verify_json(schema=definition, raw=json.dumps(value).encode())
    for section in ('a', 'r'):
        ordinary = dialog._field_definition(section, leaf, True)
        ordinary['section'] = section
        form = dialog._create_field_widget(ordinary)
        assert isinstance(form.fields['o'][0], FloatingLabelLineEdit)
        form.close()
    widget.close()
    dialog.close()


@pytest.mark.parametrize('dialect, operator, expected', [
    ('https://json-schema.org/draft/2020-12/schema', {'$ref': '#/$defs/leafOp'}, 'I2I'),
    ('http://json-schema.org/draft-07/schema#',
     {'type': 'array', 'items': [{'const': 'I2I'}, {'const': 'E1E'}], 'minItems': 2, 'maxItems': 2,
      'prefixItems': [{'const': 'NOT'}]},  # Draft 7 ignores this newer keyword.
     ['I2I', 'E1E']),
    (None,
     {'type': 'array', 'prefixItems': [{'$ref': '#/$defs/first'}], 'items': {'const': 'E1E'}},
     ['I2I', 'E1E']),
])
def test_issue_form_validates_operator_in_its_schema(wallet, dialect, operator, expected):
    app = wallet('operator-context')
    issuer = app.hby.makeHab(name='issuer')
    sad = schema().sed
    sad['$id'] = ''
    sad.pop('$schema')
    if dialect:
        sad['$schema'] = dialect
    else:
        sad['$defs'] = {'first': {'const': 'I2I'}}
    edge = {'type': 'object', 'properties': {'n': {'const': issuer.pre}, 'o': operator}, 'required': ['n', 'o']}
    if '$ref' in operator:
        edge.update({'$id': 'urn:example:edge', '$defs': {'leafOp': {'enum': ['I2I', 'E1E']}}})
    sad['properties']['e'] = {'oneOf': [{'type': 'string'}, edge]}
    schemer = scheming.Schemer(sed=sad)
    app.hby.db.schema.pin((schemer.said,), schemer)
    app.vault.db.issuers.pin((schemer.said,), issuer.pre)
    dialog = IssueCredentialDialog(app)
    _select_item(dialog.schema_dropdown, schemer.said)
    recipient = app.hby.makeHab(name='recipient')
    dialog.recipient_dropdown.addItem('Recipient', recipient.pre)
    _select_item(dialog.recipient_dropdown, recipient.pre)
    dialog._dynamic_field_widgets['nickname']['widget'].setText('Demo')
    direct, _ = dialog._edge_widget
    direct.include.setChecked(True)
    picker = direct.fields['o'][0]
    if isinstance(expected, list):
        picker.add_button.click()
        for (_, selector), value in zip(picker.rows, expected, strict=True):
            assert selector.count() == 2
            _select_item(selector, value)
    else:
        assert picker.selector.combo_box.findData('NI2I') == -1
        _select_item(picker.selector, expected)
    assert dialog._extract_edge_credentials() == {'n': issuer.pre, 'o': expected}
    assert dialog._validate_fields()
    dialog.close()


def test_individual_core_issuance_supplies_primary(wallet):
    app = wallet('individual-core')
    issuer = app.hby.makeHab(name='issuer')
    source = Path(__file__).parents[1] / 'assets/schemas/sedi/core-identity.json'
    core = scheming.Schemer(raw=source.read_bytes())
    app.hby.db.schema.pin((core.said,), core)
    app.vault.db.issuers.pin((core.said,), issuer.pre)
    dialog = IssueCredentialDialog(app)
    dialog.schema_dropdown.setCurrentIndex(dialog.schema_dropdown.combo_box.findData(core.said))
    assert dialog.schema_dropdown.combo_box.currentText() == f"SEDI Core v{core.sed['version']}"
    assert dialog._dynamic_field_widgets['givenName']['field_def']['description'] == 'Given Name'
    assert dialog._extract_credential_attributes()['primary'] is True
    assert not any('bulk issued' in box.text().lower() for box in dialog.findChildren(QCheckBox))
    assert 'Primary credential' in {label.text() for label in dialog.findChildren(QLabel)}


@pytest.mark.parametrize('count,later', [(4, True), (8, False)])
def test_bulk_core_issuance(ipex_vaults, ipex_mailbox, monkeypatch, count, later):
    from keri.core import Salter
    from locksmith.core import credentialing, registries, sedi
    from locksmith.core.messaging import delivery_route
    from test_credentialing import _issue
    from test_ipex_policy import _introduce
    from test_keri_v2_compat import _deliver_ipex

    def advance(app, done):
        for _ in range(1024):
            app.qtask.run()
            if done():
                return
        pytest.fail('Wallet operation did not complete')

    # The HTTP fixture connects one mailbox topic at a time. Hold the other
    # signed messages in the real outbox until we choose their delivery order.
    selected = None
    send = ipexing.SendIpexDoer.sendDo

    def send_selected(self, **kwa):
        if self.said == selected:
            yield from send(self, **kwa)

    monkeypatch.setattr(ipexing.SendIpexDoer, 'sendDo', send_selected)

    def deliver(sender, receiver, message, **kwa):
        nonlocal selected
        selected = message
        exn = sender.hby.db.exns.get((message,))
        ipex_mailbox(sender, receiver, sender.hby.habByPre(exn.pre), exn, None,
                     queued=True, timeout=20, **kwa)

    source, target = ipex_vaults('core-state'), ipex_vaults('core-citizen')
    issuer = source.hby.makeHab(name='issuer')
    holder = target.hby.makeHab(name='citizen')
    _introduce(target, source)
    registry = Registrar(target.rgy).makeRegistry('presentations', holder.pre)
    _anchor(holder, registry, target.rgy.store.event(registry.regk))

    schemas = {entry.sed['title']: entry for entry in credentialing.builtin_schemas().values()}
    unit, agent, core = (schemas[f'SEDI {name} Schema'] for name in ('Organizational Unit', 'Issuing Agent', 'Core'))
    for schemer in (unit, agent, core):
        source.hby.db.schema.pin((schemer.said,), schemer)
        source.vault.db.issuers.pin((schemer.said,), issuer.pre)
    stamp = '2026-12-16T00:00:00Z'
    unit_said = _issue(source, unit, issuer, {'unit': 'Licensing', 'issuedDate': stamp}, rules={'l': ''})
    authority = {'issuedDate': stamp, 'role': 'Issuer', 'name': {'value': 'Agent'}}
    if later:
        authority['rd'] = Registrar(source.rgy).makeRegistry('agent-presentations', issuer.pre).regk
    agent_said = _issue(source, agent, issuer, authority,
                        edges={'orgUnit': {'n': unit_said, 's': unit.said, 'o': 'I2I'}}, rules={'l': ''})
    attributes = {key: {'value': value} for key, value in dict(
        givenName='Alice', middleName='', familyName='Example', nameSuffix='', birthDate='2000-01-01',
        facialImageProof='', legalPresenceStatus='citizen', issuedDate=stamp, expirationDate='2030-01-01').items()}
    said = _issue(source, core, holder, dict(attributes, primary=True, rd=registry.regk),
                  edges={'utahAgent': {'n': agent_said, 's': agent.said, 'o': 'I2I'}}, rules={'l': ''})
    grant, atc = ipexing.grant(source.vault, issuer, said, holder.pre)
    ipexing.submit(source.vault, issuer, grant, atc)
    advance(source, lambda: source.vault.db.outbox.get((grant.said,)))
    _introduce(source, target)
    for regk in source.rgy.regs:
        registries.ingest(target.vault, regk, source.rgy.store.cloneTel(regk))
    deliver(source, target, grant.said)
    parent = QWidget()
    parent.app = target
    review = AcceptGrantDialog(target, parent, grant.said, save=False)
    assert review.bulk_count.currentData() == 0 and review.admit_button.text() == 'Add credential'
    review.bulk_count.setCurrentIndex(1 if count == 4 else 2)
    assert review.admit_button.text() == f'Add and request {count} copies'
    review.bulk_later.setChecked(later)
    if later:
        assert review.admit_button.text() == f'Add and authorize {count} copies'
    review.admit_button.click()
    deliver(target, source, review._pending_said)
    issue = parent.findChild(IssueCredentialDialog)
    with monkeypatch.context() as wait:
        wait.setattr(target.vault, 'registry_evidence', SimpleNamespace(
            observer_url='http://observer.example', errors={}, published=lambda reg: True,
            ensure=lambda reg, hab: hab.pre != holder.pre))
        advance(target, lambda: hasattr(issue, '_issued_said'))
        dialog = parent.findChild(GrantCredentialDialog)
        assert dialog.action_button.text() == 'Checking observer…'
        assert not dialog._pending_said
    authorization = issue._issued_said
    auth = credentialing.credential(target.vault, authorization)['sad']
    copies = auth['a']['aids']
    assert len(set(copies)) == count and holder.pre not in copies
    assert auth['s'] == 'EFcC48RyJKClqRrjRaIX3kiBTcmQOM0e2JiFoxv2EuJ2'
    assert 'rd' not in auth['a']
    prds = auth['a']['prds']
    assert [target.rgy.store.seqEvent(rid, 0).israid for rid in prds] == copies
    assert len({registry.regk, auth['rd'], *prds}) == count + 2
    assert auth['a']['index'] == '0' and auth['a']['i'] == issuer.pre
    for invalid in (dict(index='00'), dict(aids=[copies[0]] * 2), dict(prds=prds[:1]),
                    dict(prds=[auth['rd'], prds[1]]), dict(expires=stamp)):
        bad = SerderACDC(sad={**auth, 'a': {**auth['a'], **invalid}}, makify=True)
        with pytest.raises(kering.ValidationError):
            sedi.check_authorization(bad)
    assert auth['e']['primary']['n'] == said and auth['e']['primary']['o'] == 'I2I'
    assert not dialog.recipient_dropdown.isEnabled()
    target.vault.signals.emit_doer_event('RegistryEvidence', 'status_checked', {
        'operation': 'fetch', 'registry': auth['rd'], 'success': True})
    _wait_for(lambda: dialog._pending_said)
    advance(target, lambda: target.vault.db.outbox.get((dialog._pending_said,)))
    presentation = dialog._pending_said
    deliver(target, source, presentation, query=True)
    assert all(aid in source.hby.kevers and delivery_route(issuer, aid) for aid in copies)
    for reg in (registry.regk, auth['rd'], *prds):
        registries.ingest(source.vault, reg, target.rgy.store.cloneTel(reg))
    source.vault.exc.processEscrow()
    assert list(source.vault.db.inbox.getTopItemIter())
    _deliver_ipex(source.vault, b'')  # Retry the query after the Grant leaves escrow.
    source.close_vault()
    source = ipex_vaults('core-state')
    issuer = source.hby.habByPre(issuer.pre)
    state_parent = QWidget()
    state_parent.app = source
    activity = CredentialActivityPage(state_parent)
    activity.set_vault_name(source.hby.name)
    activity.show_exchange(presentation)
    _wait_for(lambda: activity._response_dialog)
    acceptance = activity._response_dialog
    assert acceptance.admit_button.text() == 'Accept and issue on request'
    with monkeypatch.context() as wait:
        checks = set()
        wait.setattr(source.vault, 'registry_evidence', SimpleNamespace(
            observer_url='http://observer.example', errors={}, published=lambda reg: True,
            ensure=lambda reg, hab: checks.add(reg) or reg not in prds))
        acceptance.admit_button.click()
        assert checks.issuperset(prds) and not acceptance.admit_button.isEnabled()
        assert not source.hby.db.erpy.get((presentation,))
    source.vault.signals.emit_doer_event('RegistryEvidence', 'status_checked', {
        'operation': 'fetch', 'registry': acceptance.registry_wait.pending[0], 'success': True})
    _wait_for(lambda: acceptance._pending_said)
    admit = source.hby.db.exns.get((acceptance._pending_said,))
    state_keys = source.vault.db.grant_keys.get((presentation,))
    # The authorization key reply must still match after a restart.
    target.close_vault()
    target = parent.app = ipex_vaults('core-citizen')
    deliver(source, target, admit.said)
    assert target.vault.db.grant_keys.get((presentation,)).salt == state_keys.salt

    with pytest.raises(kering.ValidationError, match='already closed'):
        ipexing.grant(target.vault, target.hby.habByPre(holder.pre), authorization, issuer.pre)
    if later:
        source.close_vault()
        source = state_parent.app = ipex_vaults('core-state')
        issuer = source.hby.habByPre(issuer.pre)
        activity = CredentialActivityPage(state_parent)
        activity.set_vault_name(source.hby.name)
        for _ in range(80):
            target.qtask.run()
        assert not any(item.request for item in target.vault.db.bulk.get((authorization,)).pending.values())
        target.close_vault()
        target = parent.app = ipex_vaults('core-citizen')
        page = ReceivedCredentialsListPage(parent=parent)
        page.set_vault_name(target.hby.name)
        request_button = page.table.table.cellWidget(0, page.table.columns.index('Status'))
        assert request_button.text() == 'Request copies'
        assert page.table.table.cellWidget(0, 0) is None
        request_button.click()
    primary = credentialing.credential(source.vault, said)['sad']
    registrar = Registrar(source.rgy)
    observer = ipex_vaults('core-observer')
    children = []
    master = None

    def observe():
        _introduce(source, observer)
        state = observer.rgy.sitStates.get(master.regk)
        for batch in registrar.publishedBatches(master, afterMasterSn=len(state.updates) if state else 0):
            observer.rgy.ingestSitBatch(batch)

    def poll_copy(child, grant, history, *, drop_grant=False):
        # Simulate a private response from the issuer before the Observer syncs.
        assert not observer.rgy.store.head(child.regk)
        proofs = {event.said: source.rgy.sitProofs[event.said] for event in registries._events(history)}
        polls = []

        def lookup(hab, signer, regk):
            assert (hab.pre, signer) == (holder.pre, issuer.pre)
            assert regk == child.regk  # Siblings with only an Agree must not poll.
            polls.append(runner.tyme)
            job = doing.Doer()
            job.recur = lambda tyme: True
            job.error, job.result = '', None
            if drop_grant:
                # The Grant leaves proof escrow while the request is in flight.
                wait.delitem(target.vault.auxiliary.grants, grant.said)
            if drop_grant or len(polls) == 2:
                assert not target.rgy.store.seqEvent(regk, 1)
                job.result = (history, proofs)
            return job

        worker = registries.RegistryEvidenceDoer(target.vault, private_fetch=lookup)
        worker.observer_url = 'https://observer.example'
        list(worker._discover(set()))
        assert child.regk not in worker._requests
        runner = doing.Doist(doers=[worker], tock=0.25, limit=worker.Refresh + 5)
        with monkeypatch.context() as wait:
            wait.setattr(registries, 'monotonic', lambda: runner.tyme)
            runner.do()
        if drop_grant:
            assert len(polls) == 1 and not target.rgy.store.seqEvent(child.regk, 1)
        else:
            assert len(polls) == 2 and polls[1] - polls[0] >= worker.Refresh
            assert target.rgy.store.seqEvent(child.regk, 1)

    def response(said):
        key = issuer.pre, source.hby.db.exns.get((said,)).pre
        advance(source, lambda: source.hby.db.erpy.get((said,)) or source.vault.db.copy_authorizations.get(key).error)
        assert not source.vault.db.copy_authorizations.get(key).error
        reply = source.hby.db.erpy.get((said,)).qb64
        assert source.vault.db.outbox.get((reply,))
        return reply

    wrong = source.hby.makeHab(name='other-issuer')
    # All Applies must be durable before any Offer, including after a restart.
    advance(target, lambda: all(item.request for item in target.vault.db.bulk.get((authorization,)).pending.values()))
    requests = {aid: item.request for aid, item in target.vault.db.bulk.get((authorization,)).pending.items()}
    assert len(set(requests.values())) == count
    target.close_vault()
    target = parent.app = ipex_vaults('core-citizen')
    for aid, prd in zip(copies, prds, strict=True):
        request = requests[aid]
        assert target.vault.db.outbox.get((request,))
        if aid == copies[0]:
            hab = target.hby.habByPre(aid)
            # A different signed request from the same AID must not consume its allowance.
            original = target.hby.db.exns.get((request,))
            other, atc = native_ipexing.apply(hab, issuer.pre, '', attrs={'preg': prds[1]},
                                              modifiers=original.sad['q'], ax=[True])
            _deliver_ipex(source.vault, other.raw + atc)
            assert source.vault.exc.complete(other.said)
            assert not source.vault.db.copy_authorizations.get((issuer.pre, aid)).request
        deliver(target, source, request)
        apply = source.hby.db.exns.get((request,))
        assert apply.pre == aid and apply.route == '/ipex/apply' and apply.sad['ri'] == issuer.pre
        assert apply.sad['a']['preg'] == prd
        assert [entry[0] for entry in apply.sad['q']['dp'][0]] == [core.said, agent.said, unit.said]
        assert not next(ipexing.iter_exchanges(source.vault, root_said=request))['actions']
    agreements = []
    salter = Salter(qb64=state_keys.salt)
    for index, aid in enumerate(copies):
        request = requests[aid]
        offer = response(request)
        assert source.hby.db.exns.get((offer,)).sad['p'] == request
        copy = exchanging.loadParsedNestedSubstreams(source.hby, offer)[0].serder
        child = source.rgy.regs[copy.regid]
        children.append(child)
        assert source.rgy.store.headEvent(child.regk).sn == 0
        if not index:
            master = source.rgy.regs[source.rgy.sitProofs[child.regk].master.said]
            creation, = registrar.publishedBatches(master)
            assert len(creation.children) == count
            worker = registries.RegistryEvidenceDoer(source.vault)
            list(worker._discover(set()))
            direct = {reg for reg, _, _ in worker._publications()}
            assert master.regk in direct and direct.isdisjoint(rip.said for rip in creation.children)
            with pytest.raises(kering.ValidationError, match='signed Apply'):
                ipexing.offer_copy(source.vault, wrong, child.regk, request)
            with pytest.raises(kering.ValidationError, match='own registry'):
                ipexing.offer_copy(source.vault, issuer, primary['rd'], request)
            with pytest.raises(kering.ValidationError, match='signed Apply'):
                ipexing.offer_copy(source.vault, issuer, child.regk, presentation)
        elif index == 1:
            with pytest.raises(kering.ValidationError, match='different Offer'):
                ipexing.offer_copy(source.vault, issuer, children[0].regk, request)
            assert source.vault.db.copy_authorizations.get((issuer.pre, aid)).registry == child.regk
        assert copy.uuid == Noncer(raw=salter.stretch(size=16, path=f'{index:x}', slow=False)).qb64
        assert copy.iseaid == aid and copy.sad['a']['rd'] == prds[index]
        if not index:
            with pytest.raises(kering.ValidationError, match='live signed Agree'):
                ipexing.issue_copy(source.vault, issuer, offer)
            source.vault.db.outbox.rem((offer,))  # Interrupted after retaining the Offer.
            advance(source, lambda: source.vault.db.outbox.get((offer,)))
            assert source.hby.db.erpy.get((request,)).qb64 == offer
        deliver(source, target, offer)
        assert target.hby.db.exns.get((offer,)).sad['p'] == request
        assert not next(ipexing.iter_exchanges(target.vault, root_said=request))['actions']
        advance(target, lambda: target.hby.db.erpy.get((offer,)))
        agree = target.hby.db.erpy.get((offer,)).qb64
        item = target.vault.db.bulk.get((authorization,)).pending[aid]
        assert item.registry == child.regk and item.offer == offer
        if not index:
            selected = agree
            target.vault.db.outbox.rem((agree,))
            target.close_vault()
            target = parent.app = ipex_vaults('core-citizen')
            with monkeypatch.context() as wait:
                checks = []
                wait.setattr(target.vault, 'registry_evidence', SimpleNamespace(
                    observer_url='http://observer.example', errors={},
                    ensure=lambda reg, hab: checks.append(reg)))
                advance(target, lambda: len(checks) >= 5)
                queued = target.vault.db.outbox.get((agree,))
                assert queued.status == 'pending' and queued.attempts == 0
        agreements.append((offer, copy, agree))

    received = {}
    for index in (0, 2, 1, *range(3, count)):
        aid, child = copies[index], children[index]
        hab = target.hby.habByPre(aid)
        request = requests[aid]
        offer, copy, agree = agreements[index]
        if not source.hby.db.exns.get((agree,)):
            deliver(target, source, agree)
        signed = source.hby.db.exns.get((agree,))
        assert signed.pre == aid and signed.sad['p'] == offer
        if not received:
            with pytest.raises(kering.ValidationError, match='authorized Offer'):
                ipexing.issue_copy(source.vault, wrong, agree)
            with monkeypatch.context() as missing:
                missing.delitem(source.rgy.sitProofs, child.regk)
                with pytest.raises(kering.MissingChainError, match='inclusion proof'):
                    ipexing.issue_copy(source.vault, issuer, agree)
            # Interrupt the master anchor after the issuer signs the Grant.
            def offline(*args, **kwargs):
                raise TimeoutError('Witness unavailable')

            with monkeypatch.context() as wait:
                wait.setattr(source.vault.ipex_outbox, 'receipt' if later else 'anchor', offline)
                advance(source, lambda: source.vault.db.copy_authorizations.get((issuer.pre, aid)).error)
            staged = source.vault.db.copy_authorizations.get((issuer.pre, aid))
            pending = SerderKERI(raw=staged.grant.encode())
            assert not source.vault.db.outbox.get((pending.said,))
            assert not source.vault.db.issued.get((copy.said,))
            if not later:
                # An external issuer can send its signed Grant before the batch anchor.
                _introduce(source, target)
                _deliver_ipex(target.vault, staged.grant.encode())
                assert target.hby.db.epse.get((pending.said,))
                assert not target.hby.db.erpy.get((pending.said,))
                assert not target.vault.db.accepted.get((copy.said,))
                # Another Agree can arrive while the master still needs a witness.
                deliver(target, source, agreements[2][2])
                for _ in range(80):
                    source.qtask.run()
                sibling = source.vault.db.copy_authorizations.get((issuer.pre, copies[2]))
                assert sibling.request == requests[copies[2]] and not sibling.error and not sibling.grant
                source.vault.ipex_outbox.resume_issuance(source.hby.db.exns.get((request,)))
        if not received and later:
            tip = issuer.kever.sn
            activity.refresh()
            _wait_for(lambda: any(r['root'] == request and 'Resume issuance' in r['_actions']
                                  for r in activity._rows))
            row = next(r for r in activity._rows if r['root'] == request)
            with monkeypatch.context() as wait:
                wait.setattr(ipexing.PresentIpexDoer, 'publish', offline)
                activity._on_row_action(row, 'Review')
                advance(source, lambda: source.vault.db.copy_authorizations.get((issuer.pre, aid)).error)
            binding = source.vault.db.presentations.get((pending.said, authority['rd']))
            assert binding and not source.vault.db.outbox.get((pending.said,))
            # A fresh observer check can become necessary just after the native parser saved the Grant.
            with monkeypatch.context() as wait:
                wait.setattr(source.vault, 'registry_evidence', SimpleNamespace(
                    observer_url='http://observer.example', errors={}, published=lambda reg: True,
                    ensure=lambda reg, hab: not source.vault.exc.complete(pending.said)))
                activity._on_row_action(row, 'Review')
                advance(source, lambda: source.vault.exc.complete(pending.said))
                assert not source.vault.db.outbox.get((pending.said,))
            advance(source, lambda: source.vault.db.outbox.get((pending.said,)))
            # Only the linked Issuing Agent presentation needs a new KEL event.
            assert issuer.kever.sn == tip + 1
            assert source.vault.db.presentations.get((pending.said, authority['rd'])) == binding
        grant = source.hby.db.exns.get((response(agree),))
        if not received:
            with pytest.raises(kering.ValidationError, match='live signed Agree'):
                ipexing.issue_copy(source.vault, issuer, agree)
            assert source.hby.db.erpy.get((agree,)).qb64 == grant.said
        assert source.rgy.store.headEvent(child.regk).sn == 1
        assert grant.sad['p'] == agree and grant.sad['a']['o'] == [copy.said]
        if not received and not later:
            # Only the issuer KEL advances. The holder gets no second Grant.
            assert grant.said == pending.said
            _introduce(source, target)
        else:
            deliver(source, target, grant.said)
        advance(source, lambda: source.vault.db.issued.get((copy.said,)))
        assert credentialing.credential(source.vault, copy.said)['status']['et'] == 'issued'
        assert not source.vault.db.copy_authorizations.get((issuer.pre, aid)).error
        if later:
            registries.ingest(target.vault, authority['rd'], source.rgy.store.cloneTel(authority['rd']))
        assert target.hby.db.epse.get((grant.said,))
        assert not target.vault.db.accepted.get((copy.said,))
        assert not target.vault.db.grant_keys.get((grant.said,))
        salt = Noncer(raw=salter.stretch(size=16, path=f'BulkRegistrySalt.{index:x}.{child.regk}',
                                         slow=False)).qb64
        assert salt == sedi.registry_salt(salter, index, child.regk)
        assert not target.hby.db.erpy.get((grant.said,))
        if not received:
            from datetime import timedelta
            from keri.help import helping
            target.close_vault()
            target = parent.app = ipex_vaults('core-citizen')
            hab = target.hby.habByPre(aid)
            with monkeypatch.context() as wait:
                future = helping.nowUTC() + timedelta(hours=6)
                wait.setattr(helping, 'nowUTC', lambda: future)
                target.vault.exc.processEscrow()
            assert target.hby.db.epse.get((grant.said,))
            assert not target.vault.db.accepted.get((copy.said,))
        for _ in range(40):
            target.qtask.run()
        assert not target.vault.db.accepted.get((copy.said,))
        assert not target.hby.db.erpy.get((grant.said,))
        assert not target.rgy.store.seqEvent(child.regk, 1)
        assert not target.vault.db.bulk.get((authorization,)).error
        if len(received) in (0, 2):
            pending = ReceivedCredentialsListPage(parent=parent)
            pending.set_vault_name(target.hby.name)
            table = pending.table.table
            assert table.item(0, 2).text() == f'{len(received)} of {count} ready'
            table.cellWidget(0, 0).click()
            assert table.rowCount() == count + 1
            for number, subject in enumerate(copies, 1):
                assert table.item(number, 0).text().strip().split(' · ')[0] == f'Copy {number}'
                if subject in received:
                    assert table.item(number, 2).text() == 'Active'
                else:
                    assert table.item(number, 2).text() == 'Pending'
                    assert table.cellWidget(number, 4) is None
        history = source.rgy.store.cloneTel(child.regk)
        with pytest.raises(kering.KeriError):
            registries.ingest(target.vault, child.regk, history)
        assert not target.hby.db.erpy.get((grant.said,))
        if not received:
            poll_copy(child, grant, history, drop_grant=True)
        poll_copy(child, grant, history)
        if not received:
            first_copy = copy
            target.vault.exc.processEscrow()
            # A previously verified opening must not hide a wrong derivation at Admit.
            with monkeypatch.context() as patch:
                patch.setattr(sedi, 'registry_salt', lambda *_: Salter().qb64)
                with pytest.raises(kering.ValidationError, match='authorized registry salt'):
                    ipexing.admit(target.vault, hab, grant.said)
            assert not target.hby.db.erpy.get((grant.said,))
        advance(target, lambda: target.vault.db.accepted.get((copy.said,)))
        reply = target.hby.db.exns.get((target.hby.db.erpy.get((grant.said,)).qb64,))
        deliver(target, source, reply.said)
        assert source.hby.db.erpy.get((grant.said,)).qb64 == reply.said
        assert ipexing.admit(target.vault, hab, grant.said)[0].said == reply.said
        received[aid] = child.regk
        target.close_vault()
        target = parent.app = ipex_vaults('core-citizen')
        assert credentialing.credential(target.vault, said, received=True)['sad'] == primary
        saved = credentialing.credential(target.vault, copy.said, received=True)
        assert saved['sad'] == copy.sad and saved['status']['et'] == 'issued'
        assert target.vault.db.bulk.get((authorization,)).registries == received
    received = [received[aid] for aid in copies]
    assert len(set(received)) == count
    worker = registries.RegistryEvidenceDoer(target.vault)
    worker.observer_url = 'https://observer.example'
    list(worker._discover(set()))
    for aid, reg, prd in zip(copies, received, prds, strict=True):
        assert worker._requests[reg].pre == worker._requests[prd].pre == aid
    assert all(credentialing.credential(target.vault, cid, received=True)['status']['et'] == 'issued'
               for (cid,), _ in target.vault.db.accepted.getTopItemIter())
    assert len(list(target.vault.db.accepted.getTopItemIter())) == count + 1

    observe()
    # Present one saved copy without introducing the primary or the other copy identifiers.
    verifier = ipex_vaults('core-verifier')
    recipient = verifier.hby.makeHab(name='verifier')
    _introduce(verifier, target)
    hab = target.hby.habByPre(copy.iseaid)
    proof, atc = ipexing.grant(target.vault, hab, copy.said, recipient.pre)
    ipexing.submit(target.vault, hab, proof, atc)
    advance(target, lambda: target.vault.db.outbox.get((proof.said,)))
    deliver(target, verifier, proof.said)
    for reg in (copy.regid, copy.sad['a']['rd'], *(credentialing.credential(source.vault, s)['sad']['rd']
                                                   for s in (agent_said, unit_said))):
        registries.ingest(verifier.vault, reg, target.rgy.store.cloneTel(reg), sit_proofs=observer.rgy.sitProofs)
    verifier.vault.exc.processEscrow()
    ipexing.admit(verifier.vault, recipient, proof.said)
    assert verifier.vault.db.accepted.get((copy.said,)).grant == proof.said
    assert holder.pre not in verifier.hby.kevers
    assert [aid for aid in copies if aid in verifier.hby.kevers] == [copy.iseaid]

    page = ReceivedCredentialsListPage(parent=parent)
    page.set_vault_name(target.hby.name)
    row = next(row for row in page.table._static_data if row['SAID'] == said)
    assert page.table.table.rowCount() == 1
    assert row['Status'] == f'{count} copies available'
    page.table.table.cellWidget(0, 0).click()
    assert page.table.table.rowCount() == count + 1
    assert page.table._current_page_data[-1]['SAID'] == copy.said
    assert 'Unused' in page.table._current_page_data[1]['Credential']
    assert 'Unused' not in page.table._current_page_data[-1]['Credential']

    from locksmith.ui.vault.credentials.start import StartExchangeDialog
    from locksmith.ui.vault.identifiers.list import IdentifierListPage
    identifiers = IdentifierListPage(parent)
    identifiers.set_vault_name(target.hby.name)
    assert identifiers.table.total_items == 1
    identifiers.show_copies.click()
    assert identifiers.table.total_items == count + 1
    target.vault.org.replace(recipient.pre, {'alias': 'Rental agency'})
    target.vault.org.replace(issuer.pre, {'alias': 'State'})
    share = StartExchangeDialog(target, parent, 'Offer', credential_said=said, received=True)
    share.recipient.setCurrentIndex(share.recipient.combo_box.findData(recipient.pre))
    assert share.selection.currentData() == copy.said and share.sender.currentData() == copies[-1]
    share.recipient.setCurrentIndex(share.recipient.combo_box.findData(issuer.pre))
    assert share.selection.currentData() == first_copy.said and share.sender.currentData() == copies[0]
    share.selection.setCurrentIndex(share.selection.combo_box.findData(copy.said))
    assert share.sender.currentData() == copies[-1] and not share.offer_explanation.isHidden()
    share.close()
    with pytest.raises(kering.ValidationError, match='identifier that holds'):
        ipexing.grant(target.vault, target.hby.habByPre(holder.pre), copy.said, recipient.pre)

    page._on_row_action(row, 'Additional copies…')
    top_up = parent.findChildren(IssueCredentialDialog)[-1]
    top_up._quantity.setCurrentIndex(1)
    top_up.issue_button.click()
    advance(target, lambda: hasattr(top_up, '_issued_said'))
    batch = target.vault.db.bulk.get((top_up._issued_said,))
    assert batch.index == count and batch.requested and len(batch.aids) == 8
    assert set(batch.aids).isdisjoint(copies)
    # Immediate mode still waits for the issuer's signed authorization receipt.
    presentation = top_up._grant_dialog._pending_said
    advance(target, lambda: target.vault.db.outbox.get((presentation,)))
    deliver(target, source, presentation, query=True)
    assert not target.vault.db.bulk.get((top_up._issued_said,)).pending[batch.aids[0]].request
    auth = credentialing.credential(target.vault, top_up._issued_said)['sad']
    for reg in (registry.regk, auth['rd'], *auth['a']['prds']):
        registries.ingest(source.vault, reg, target.rgy.store.cloneTel(reg))
    source.vault.exc.processEscrow()
    _deliver_ipex(source.vault, b'')
    admit, _ = ipexing.admit(source.vault, issuer, presentation, send=True)
    deliver(source, target, admit.said)
    advance(target, lambda: all(item.request for item in target.vault.db.bulk.get((top_up._issued_said,)).pending.values()))
    top_requests = target.vault.db.bulk.get((top_up._issued_said,)).pending
    request = top_requests[batch.aids[0]].request
    deliver(target, source, request)
    apply = source.hby.db.exns.get((request,))
    assert apply.pre == batch.aids[0]
    # An ordinary saved Admit did not authorize automatic issuance.
    assert not source.vault.db.copy_authorizations.get((issuer.pre, apply.pre)).request
    # Refuse changed disclosure terms or a different index even with identical personal fields.
    next_child = registrar.makeRegistry(apply.pre, issuer.pre)
    offered = sedi.core_copy(primary, sedi.bulk_salt(source.vault, top_up._issued_said),
                             batch.index if later else 0, apply.pre, next_child.regk, apply.sad['a']['preg'])
    bad, atc = native_ipexing.offer(issuer, 'Offer copy', offered, apply=apply, ax=[True],
                                    artifacts=[SerderACDC(sad=credentialing.credential(source.vault, s)['sad'])
                                               for s in (agent_said, unit_said)],
                                    attrs={'preg': apply.sad['a']['preg']}, modifiers={'dp': [[]]} if later else apply.sad['q'])
    _deliver_ipex(target.vault, bad.raw + atc)
    advance(target, lambda: target.vault.db.bulk.get((top_up._issued_said,)).error)
    assert not target.hby.db.erpy.get((bad.said,))
    pending = target.vault.db.bulk.get((top_up._issued_said,)).pending
    assert ('Unexpected terms' if later else 'does not match') in pending[apply.pre].error
    assert all(not pending[aid].error for aid in batch.aids[1:])
    page.set_vault_name(target.hby.name)
    row = next(row for row in page.table._static_data if row['SAID'] == said)
    page.table.table.cellWidget(0, 0).click()
    assert page.table.table.item(count + 1, 2).text() == 'Paused'
    resume = page.table.table.cellWidget(0, page.table.columns.index('Status'))
    assert resume.text() == 'Resume copies' and pending[apply.pre].error in resume.toolTip()
    resume.click()
    assert not target.vault.db.bulk.get((top_up._issued_said,)).error
    assert page.table.table.item(0, 2).text() == f'{count} of {count + 8} ready'
    assert 'Stop copies' in row['_actions']
    page._on_row_action(row, 'Stop copies')
    page.findChild(QMessageBox).button(QMessageBox.StandardButton.Yes).click()
    assert not target.vault.db.bulk.get((top_up._issued_said,)).active
    assert page.table.table.rowCount() == count + 1  # Only the earlier copies remain.
    assert target.vault.db.outbox.get((request,)).status == 'submitted'
    for stopped in (presentation, request):
        with pytest.raises(kering.ValidationError, match='stopped'):
            ipexing.retry(target.vault, stopped)
    assert not target.vault.db.outbox.get((top_requests[batch.aids[1]].request,))
    assert sedi.next_index(target.vault, said) == count + 8
    with pytest.raises(ValueError, match='No authorized copies'):
        ipexing.request_copies(target.vault, top_up._issued_said)

    # Exercise the issuing wallet's revocation action with its own retained proof.
    from locksmith.ui.vault.credentials.issued.revoke import RevokeCredentialDialog

    inventory = IssuedCredentialsListPage(state_parent)
    inventory.set_vault_name(source.hby.name)
    second = source.vault.db.copy_authorizations.get((issuer.pre, copies[1])).credential
    assert all(row['SAID'] != second for row in inventory.table._current_page_data)
    inventory.table.header.search_input.setText(copies[1])
    original, *issued = inventory.table._current_page_data
    assert original['SAID'] == said and len(issued) == count
    row = issued[1]
    assert row['SAID'] == second and row['Credential'].strip() == 'Copy 2'
    assert 'Revoke' in row['_actions'] and 'Grant' not in row['_actions']
    inventory._on_row_action(row, 'Revoke')
    revoke = state_parent.findChild(RevokeCredentialDialog)
    assert any('Copy 2' in label.text() and original['Recipient'] in label.text() for label in revoke.findChildren(QLabel))
    revoke.revoke_button.click()
    advance(source, lambda: credentialing.credential(source.vault, second)['status']['et'] == 'revoked')
    assert not source.rgy.store.anchor(source.rgy.store.head(received[1]).qb64)
    # A later batch revokes the last copy while the first remains issued.
    _, revoked = registrar.issue(children[-1], copy, state='revoked', salt=salt, slow=False)
    _, vacuous = registrar.vacate(children[0], salt=sedi.registry_salt(salter, 0, received[0]), slow=False)
    list(source.vault.ipex_outbox.anchor_batch(registrar, master, [vacuous, revoked], source.vault.receiptor, {}))
    observe()
    _introduce(source, target)
    for reg in (received[0], received[1], received[-1]):
        registries.ingest(target.vault, reg, source.rgy.store.cloneTel(reg), sit_proofs=observer.rgy.sitProofs)
    target.close_vault()
    target = parent.app = ipex_vaults('core-citizen')
    assert credentialing.credential(target.vault, first_copy.said, received=True)['status']['et'] == 'issued'
    assert credentialing.credential(target.vault, second, received=True)['status']['et'] == 'revoked'
    assert credentialing.credential(target.vault, copy.said, received=True)['status']['et'] == 'revoked'
    assert sedi.copy_recipients(target.vault, copies)[copies[-1]] == {recipient.pre}
    share = StartExchangeDialog(target, parent, 'Offer', credential_said=said, received=True)
    assert share.selection.combo_box.findData(copy.said) == -1
    assert share.selection.combo_box.findData(second) == -1
    share.recipient.setCurrentIndex(share.recipient.combo_box.findData(issuer.pre))
    assert share.selection.currentData() == first_copy.said
    sent = []
    share.submitted.connect(sent.append)
    share.send_button.click()
    assert sent, share.error.text()
    offer = target.hby.db.exns.get((sent[0],))
    assert offer.route == '/ipex/offer' and offer.pre == first_copy.iseaid and offer.sad['ri'] == issuer.pre
    assert sedi.copy_recipients(target.vault, copies)[first_copy.iseaid] == {issuer.pre}
    page = ReceivedCredentialsListPage(parent=parent)
    page.set_vault_name(target.hby.name)
    page.table.header.search_input.setText(first_copy.iseaid)
    assert page.table.table.rowCount() == count + 1
    page.table.table.cellWidget(0, 0).click()
    assert page.table.table.rowCount() == 1
    source.close_vault()
    source = ipex_vaults('core-state')
    assert credentialing.credential(source.vault, first_copy.said)['status']['et'] == 'issued'
    assert credentialing.credential(source.vault, second)['status']['et'] == 'revoked'


def test_issue_form_preserves_structured_attributes_and_schema_nonce(wallet, monkeypatch):
    app = wallet('structured-issue')
    issuer, recipient = app.hby.makeHab(name='issuer'), app.hby.makeHab(name='recipient')
    sad = schema().sed
    sad['$id'] = ''
    sad['properties'].pop('rd')
    sad['required'].remove('rd')
    attributes = sad['properties']['a']
    attributes['properties'].pop('dt')
    attributes['required'].remove('dt')
    attributes['properties'].update({
        'suffix': {'type': 'string'},
        'birthDate': {'type': 'string', 'description': 'Date of birth RFC-3339/ISO-8601 time MBZ'},
        'facialImageProof': {'type': 'string', 'description': 'Image typed media block SAID'},
        'proofingDatetime': {'type': 'string', 'description': 'Proofing session datetime RFC-3339/ISO-8601'},
        'residence': {'type': 'object', 'properties': {
            'city': {'type': 'string', 'minLength': 1, 'pattern': '^Provo$'},
            'since': {'type': 'string', 'description': 'Start Date as RFC-3339/ISO-8601 time MBZ'}},
                      'required': ['city'], 'additionalProperties': False},
        'attestation': {'type': 'object', 'properties': {
            'approved': {'type': 'boolean', 'const': True},
            'region': {'type': 'string', 'const': 'Utah'}}, 'required': ['approved', 'region']},
    })
    attributes['required'].extend(['suffix', 'residence', 'birthDate', 'facialImageProof', 'proofingDatetime'])
    nonce = Noncer().qb64
    sad['properties']['u'] = {'type': 'string', 'const': nonce}
    sad['properties']['r'] = {'oneOf': [{'type': 'string'}, {'type': 'object',
        'properties': {'d': {'type': 'string'}, 'l': {'type': 'string'}}, 'required': ['d', 'l']}]}
    schemer = scheming.Schemer(sed=sad)
    app.hby.db.schema.pin(keys=(schemer.said,), val=schemer)
    app.vault.db.issuers.pin(keys=(schemer.said,), val=issuer.pre)
    dialog = IssueCredentialDialog(app)
    dialog.schema_dropdown.setCurrentIndex(1)
    modes = dialog.authentication_dropdown.combo_box
    assert not modes.model().item(modes.findData('registry')).isEnabled()
    assert modes.currentData() == 'anchor'
    modes.setCurrentIndex(modes.findData('signature'))
    dialog.local_radio.setChecked(True)
    dialog.recipient_dropdown.setCurrentIndex(dialog.recipient_dropdown.combo_box.findData(recipient.pre))
    dialog._dynamic_field_widgets['nickname']['widget'].setText('Alice')
    editor = dialog._dynamic_field_widgets['residence']['widget'].fields['city'][0]
    residence = dialog._dynamic_field_widgets['residence']['widget']
    since = residence.fields['since'][0]
    assert 'Use YYYY-MM-DD.' in [label.text() for label in residence.findChildren(QLabel)]
    assert since.line_edit.accessibleDescription() == 'Use YYYY-MM-DD.'
    since.setText('2020-01-02')
    birth_date = dialog._dynamic_field_widgets['birthDate']['widget']
    proofing_time = dialog._dynamic_field_widgets['proofingDatetime']['widget']
    image_proof = dialog._dynamic_field_widgets['facialImageProof']['widget']
    assert image_proof.toolTip() == 'Image typed media block SAID'
    assert image_proof.line_edit.accessibleName() == 'Image typed media block SAID'
    fixed = dialog._dynamic_field_widgets['attestation']['widget']
    fixed.include.setChecked(True)
    assert [label.text() for label in fixed.fields['approved'][0].findChildren(QLabel)] == ['approved', 'Yes']
    assert [label.text() for label in fixed.fields['region'][0].findChildren(QLabel)] == ['region', 'Utah']
    assert not fixed.fields['approved'][0].findChildren(QCheckBox)
    assert not fixed.fields['region'][0].findChildren(FloatingLabelLineEdit)
    errors = []
    monkeypatch.setattr(dialog, 'show_error', errors.append)
    auth_requests = []
    monkeypatch.setattr(dialog, '_show_auth_step', lambda hab: auth_requests.append(hab.pre))
    modes.setCurrentIndex(modes.findData('anchor'))
    issuer.kever.wits.append('unused-witness')
    editor.setText('')
    dialog._on_issue()
    assert errors and app.queued == [] and auth_requests == []
    editor.setText('Other city')
    dialog._on_issue()
    assert 'does not match' in errors[-1]
    assert app.queued == [] and auth_requests == []
    editor.setText('Provo')
    assert dialog._validate_fields()  # Empty DOB and image reference remain schema-valid.
    assert dialog._extract_credential_attributes()['birthDate'] == ''
    assert dialog._extract_credential_attributes()['proofingDatetime'] == ''
    for invalid in ('2001-02-29', '2000-13-01', '20000229', '02/29/2000'):
        birth_date.setText(invalid)
        errors.clear()
        dialog._on_issue()
        assert errors and app.queued == [] and auth_requests == []
    birth_date.setText('2000-02-29')
    for invalid in ('2026-02-29 14:30', '2026-10-13 24:00', '2026-10-13', '2026-1-3 4:30'):
        proofing_time.setText(invalid)
        errors.clear()
        dialog._on_issue()
        assert errors and app.queued == [] and auth_requests == []
    proofing_time.setText('2026-10-13 14:30')
    dialog._on_issue()
    preview, = app.queued
    doing.Doist(doers=[preview], limit=1.0, tock=0.03125).do()
    app.queued.remove(preview)
    assert auth_requests == [issuer.pre] and app.queued == []
    # Signature issuance needs no new KEL event, even when the issuer has witnesses.
    modes.setCurrentIndex(modes.findData('signature'))
    dialog._on_issue()
    issuer.kever.wits.clear()
    assert len(app.queued) == 1
    doing.Doist(doers=app.queued, limit=1.0, tock=0.03125).do()
    ((_,), record), = app.vault.db.issued.getTopItemIter()
    acdc = SerderACDC(raw=record.raw.encode())
    assert acdc.sad['u'] == nonce
    assert acdc.sad['a']['suffix'] == ''
    assert acdc.sad['a']['birthDate'] == '2000-02-29T00:00:00.000000+00:00'
    assert acdc.sad['a']['facialImageProof'] == ''
    assert acdc.sad['a']['proofingDatetime'] == '2026-10-13T14:30:00.000000+00:00'
    assert acdc.sad['a']['residence'] == {'city': 'Provo', 'since': '2020-01-02T00:00:00.000000+00:00'}
    assert acdc.sad['a']['attestation'] == {'approved': True, 'region': 'Utah'}
    assert 'dt' not in acdc.sad['a'] and 'rd' not in acdc.sad and 'r' not in acdc.sad
    assert app.vault.rgy.regs == {}
    assert schemer.verify(raw=acdc.raw)

    from locksmith.ui.vault.credentials.presentation import credential_details
    for view in (credential_details(app.vault, acdc.sad),
                 ViewIssuedCredentialDialog('', app, acdc.said)):
        labels = {label.text() for label in view.findChildren(QLabel)}
        assert {'Date of birth', 'Image typed media block SAID', 'Proofing session datetime'} <= labels
        assert not any('RFC-3339' in label for label in labels)
        assert acdc.sad['a']['birthDate'] in labels  # Values stay exact; only labels change.


def test_issue_reviews_each_prior_registry_anchor_before_witness_authentication(wallet, qapp, monkeypatch):
    from keri.core import eventing
    from locksmith.core.receipting import LocksmithReceiptor

    app = wallet('issuance-recovery-approval')
    issuer = app.hby.makeHab(name='issuer')
    holder = app.hby.makeHab(name='holder')
    witness = app.hby.makeHab(name='witness', transferable=False)
    issuer.rotate(adds=[witness.pre], toad=1)
    parser = parsing.Parser(kvy=eventing.Kevery(db=app.hby.db, lax=True, local=False), version=kering.Vrsn_2_0)
    parser.parse(ims=bytearray(witness.witness(issuer.kever.serder, version=kering.Vrsn_2_0, gvrsn=kering.Vrsn_2_0)))
    assert issuer.db.fullyWitnessed(issuer.kever.serder)

    def prior_registry(name):
        registry = Registrar(rgy=app.vault.rgy).makeRegistry(name=name, prefix=issuer.pre)
        issuer.interact(data=[dict(i=registry.regk, s='0', d=registry.regk)])
        return registry.regk

    prior = [prior_registry('first'), prior_registry('second')]
    schemer = schema()
    app.hby.db.schema.pin((schemer.said,), schemer)
    app.vault.db.issuers.pin((schemer.said,), issuer.pre)
    calls = []

    def get(self, pre, sn=None):
        calls.append(('get', sn))
        yield self.tock

    def receipt(self, pre, sn=None, auths=None):
        calls.append(('receipt', sn))
        assert auths[witness.pre].startswith('234567#')
        parser.parse(ims=bytearray(witness.witness(issuer.getOwnEvent(sn)[0], version=kering.Vrsn_2_0,
                                                   gvrsn=kering.Vrsn_2_0)))
        yield self.tock

    monkeypatch.setattr(LocksmithReceiptor, 'get', get)
    monkeypatch.setattr(LocksmithReceiptor, 'receipt', receipt)

    def advance():
        while app.queued:
            worker = app.queued.pop(0)
            doing.Doist(doers=[worker], tock=0.03125, limit=1.0).do()
            qapp.processEvents()

    dialog = IssueCredentialDialog(app)
    dialog.open()
    _select_item(dialog.schema_dropdown, schemer.said)
    dialog.local_radio.setChecked(True)
    _select_item(dialog.recipient_dropdown, holder.pre)
    nickname = dialog._dynamic_field_widgets['nickname']['widget']
    nickname.setText('Alice')
    dialog.issue_button.click()
    assert not nickname.isEnabled()
    advance()
    assert dialog.issue_button.text() == 'Approve recovery' and dialog._review_text.isVisible()
    for sn, regk in enumerate(prior, start=2):
        assert f'Event {sn}\nCreate registry {regk}' in dialog._review_text.text()
    assert dialog._auth_panel is None
    dialog.cancel_button.click()
    assert dialog.cancel_button.text() == 'Cancel'
    advance()
    assert nickname.isEnabled() and not calls and not list(app.vault.db.issued.getTopItemIter())
    assert set(app.vault.rgy.regs) == set(prior)

    dialog.issue_button.click()
    advance()
    dialog.issue_button.click()
    assert dialog.issue_button.text() == 'Authenticate' and not calls
    dialog._auth_panel.passcode_fields[witness.pre].setText('123456')
    added = prior_registry('third')
    dialog.issue_button.click()
    advance()
    assert not calls and not list(app.vault.db.issued.getTopItemIter())
    assert dialog.issue_button.text() == 'Approve recovery'
    assert f'Event 4\nCreate registry {added}' in dialog._review_text.text()
    dialog.issue_button.click()
    field = dialog._auth_panel.passcode_fields[witness.pre]
    assert field.text() == '' and not calls
    field.setText('234567')
    dialog.issue_button.click()
    advance()
    assert [sn for operation, sn in calls if operation == 'receipt'] == [2, 3, 4, 5, 6]
    assert len(list(app.vault.db.issued.getTopItemIter())) == 1
    assert dialog.issue_button.text() == 'Grant…' and dialog._auth_panel is None
    dialog.close()


@pytest.mark.parametrize('witness_count,batch', [(1, False), (4, False), (4, True), (8, False)])
def test_issue_auth_sizing_survives_errors_and_back(wallet, witness_count, batch):
    app = wallet('issue-auth-sizing')
    issuer = app.hby.makeHab(name='issuer')
    witnesses = [app.hby.makeHab(name=f'witness-{i}').pre for i in range(witness_count)]
    issuer.kever.wits.extend(witnesses)
    if batch:
        app.plugin_manager = SimpleNamespace(
            get_witness_batches=lambda vault, pre: SimpleNamespace(batches=[witnesses]))
    dialog = IssueCredentialDialog(app)
    dialog._issue_content_widget.setMinimumHeight(1000)
    dialog.open()
    form_height = dialog.height()
    dialog.show_error('Enter a valid date.')
    QTest.qWait(350)
    dialog._show_auth_step(issuer)
    auth_height = dialog.height()
    assert auth_height < form_height
    QTest.qWait(350)
    assert dialog.height() == auth_height
    assert dialog.scroll_area.verticalScrollBar().isVisible() == (witness_count > 4)
    dialog.show_error('Enter the witness code.')
    QTest.qWait(350)
    dialog._show_issue_step()
    QTest.qWait(350)
    assert dialog.height() == form_height
    assert dialog._issue_content_widget.isVisible()
    assert dialog.scroll_area.verticalScrollBar().isVisible()
    assert not app.queued


def test_issue_form_resets_constants_and_rejects_stale_context(wallet, monkeypatch):
    app = wallet('issue-guard')
    issuer = app.hby.makeHab(name='issuer')
    constant = schema().sed
    constant['$id'] = ''
    constant['properties']['a']['properties']['fixed'] = {'type': 'string', 'const': 'first'}
    first, second = scheming.Schemer(sed=constant), schema()
    for schemer in (first, second):
        app.hby.db.schema.pin(keys=(schemer.said,), val=schemer)
        app.vault.db.issuers.pin(keys=(schemer.said,), val=issuer.pre)
    dialog = IssueCredentialDialog(app)
    picker = dialog.schema_dropdown.combo_box
    picker.setCurrentIndex(picker.findData(first.said))
    assert dialog._extract_credential_attributes()['fixed'] == 'first'
    picker.setCurrentIndex(picker.findData(second.said))
    assert 'fixed' not in dialog._extract_credential_attributes()

    holder = app.hby.makeHab(name='holder')
    request = ipexing.start(app.vault, holder, issuer.pre, 'Apply', schema=second.said)
    parent = QWidget()
    dialog = IssueCredentialDialog(app, parent, request_said=request)
    dialog._dynamic_field_widgets['nickname']['widget'].setText('New credential')
    errors = []
    monkeypatch.setattr(dialog, 'show_error', errors.append)
    original = app.vault
    original.closed = True
    dialog.issue_button.click()
    assert errors and app.queued == []
    original.closed = False
    app.vault = wallet('replacement').vault
    dialog.issue_button.click()
    assert len(errors) == 2 and app.queued == []
    app.vault = original
    ipexing.respond(original, request, 'Spurn')
    dialog.issue_button.click()
    assert len(errors) == 3 and app.queued == []
    assert list(original.db.issued.getTopItemIter()) == []

    # A closed dialog's issuance can finish after another request has started.
    dialogs = []
    for name in ('Earlier', 'Current'):
        request = ipexing.start(original, holder, issuer.pre, 'Apply', schema=second.said)
        pending = IssueCredentialDialog(app, parent, request_said=request)
        pending._dynamic_field_widgets['nickname']['widget'].setText(name)
        pending.issue_button.click()
        dialogs.append(pending)
        if name == 'Earlier':
            pending.close()
    created = []
    dialogs[1].credential_created.connect(created.append)
    earlier, current = app.queued
    doing.Doist(doers=[earlier], limit=1.0, tock=0.03125).do()
    assert created == []
    assert not dialogs[1].issue_button.isEnabled()
    doing.Doist(doers=[current], limit=1.0, tock=0.03125).do()
    said, = created
    record = original.db.issued.get((said,))
    assert SerderACDC(raw=record.raw.encode()).sad['a']['nickname'] == 'Current'


def test_grant_transport_events_do_not_imply_remote_receipt(wallet, monkeypatch):
    app = wallet('grant-ui')
    issuer = app.hby.makeHab(name='issuer')
    recipient = app.hby.makeHab(name='recipient')
    acdc, _, schemer = issue(app, issuer, recipient.pre)
    app.vault.org.update(recipient.pre, {'alias': 'Recipient'})
    other = app.hby.makeHab(name='other')
    contacts = [{'id': other.pre, 'alias': 'Other'}, {'id': recipient.pre, 'alias': 'Recipient'}]
    monkeypatch.setattr(app.vault.org, 'list', lambda: contacts)
    parent = QWidget()
    dialog = GrantCredentialDialog(app=app, parent=parent, credential_said=acdc.said,
                                   credential_schema=schemer.sed['title'], credential_issuer=issuer.pre)
    assert dialog.recipient_dropdown.currentData() == recipient.pre
    success, errors = [], []
    monkeypatch.setattr(dialog, 'show_success', success.append)
    monkeypatch.setattr(dialog, 'show_error', errors.append)
    dialog._on_grant()
    assert app.queued == []  # The vault already owns its worker.
    ((said,), record), = app.vault.db.outbox.getTopItemIter()
    assert record.status == 'pending'
    retained = exchanging.serializeMessage(app.hby, said)
    app.vault.signals.emit_doer_event('Ipex', 'transport_submitted', {'said': 'unrelated'})
    assert not success and not errors
    assert dialog.action_button.text() == 'Sending...'
    assert dialog.cancel_button.text() == 'Close'
    assert 'retries automatically' in dialog.delivery_notice.text()
    app.vault.signals.emit_doer_event('Ipex', 'send_failed', {'said': said, 'error': 'No endpoint'})
    assert errors == ['Failed to send: No endpoint']
    assert dialog.action_button.isEnabled()
    assert dialog.action_button.text() == 'Retry sending'
    dialog._on_grant()
    assert exchanging.serializeMessage(app.hby, said) == retained
    assert [keys for keys, _ in app.vault.db.outbox.getTopItemIter()] == [(said,)]
    assert not dialog.recipient_dropdown.isEnabled()
    # A late result from this vault cannot update a dialog after a vault switch.
    old_vault = app.vault
    app.vault = wallet('other-vault').vault
    old_vault.signals.emit_doer_event('Ipex', 'transport_submitted', {'said': said})
    assert not success


def test_pending_import_does_not_open_acceptance_or_add_wallet_credential(wallet, tmp_path, monkeypatch):
    sender, receiver = wallet('import-source'), wallet('import-target')
    issuer = sender.hby.makeHab(name='issuer')
    holder = receiver.hby.makeHab(name='holder')
    acdc, proof, _ = issue(sender, issuer, holder.pre)
    receiver.vault.mbx.parser.parse(ims=bytearray(issuer.replay(gvrsn=kering.Vrsn_2_0)), local=False)
    exn, atc = native_ipexing.grant(issuer, holder.pre, 'Grant', proof)
    source = tmp_path / 'grant.cesr'
    source.write_bytes(exn.raw + atc)
    dialog = AcceptCredentialDialog(app=receiver, parent=QWidget())
    errors = []
    monkeypatch.setattr(dialog, 'show_error', errors.append)
    monkeypatch.setattr(AcceptGrantDialog, 'open', lambda self: pytest.fail('Pending grant opened acceptance'))
    dialog.file_path_field.setText(str(source))
    dialog._on_load()
    assert not receiver.vault.exc.complete(exn.said)
    assert receiver.vault.db.accepted.get(keys=(acdc.said,)) is None
    assert errors and 'pending' in errors[0].lower()
    assert dialog.load_button.isEnabled()


@pytest.mark.parametrize('cancel_export', [False, True])
def test_grant_notification_and_file_acceptance_use_verified_native_evidence(
        wallet, tmp_path, monkeypatch, cancel_export):
    app = wallet('accept-ui')
    issuer, holder = app.hby.makeHab(name='issuer'), app.hby.makeHab(name='holder')
    acdc, _, schemer = issue(app, issuer, holder.pre)
    grant, atc = ipexing.grant(app.vault, issuer, acdc.said, holder.pre, 'Native grant')
    ipexing.prepare(app.vault, issuer, grant, atc)
    parent = QWidget()
    parent.app = app
    notifications = NotificationsListPage(parent=parent)
    app.vault.notifier.add({'r': '/xip/ipex/grant', 'd': grant.said})
    notifications._load_notifications()
    row, = [row for row in notifications.table._static_data if row.get('_said') == grant.said]
    assert row['Type'] == 'GRANT'
    assert schemer.sed['title'] in row['Message']
    assert 'Native grant' in row['Message']
    assert 'View Activity' in notifications._get_row_actions(row)[0]
    received = ReceivedCredentialsListPage(parent=parent)
    received.set_vault_name(app.hby.name)
    dialog = AcceptGrantDialog(app=app, parent=parent, grant_said=grant.said, save=True)
    assert dialog.credential_said == acdc.said
    assert dialog.recipient == holder.pre
    assert any(label.text() == schemer.sed['title'] for label in dialog.findChildren(QLabel))
    assert app.vault.db.accepted.get(keys=(acdc.said,)) is None
    target = tmp_path / 'admit.cesr'
    monkeypatch.setattr('locksmith.ui.vault.credentials.received.accept_grant.QFileDialog.getSaveFileName',
                        lambda *a, **k: ('' if cancel_export else str(target), 'CESR'))
    dialog._on_admit()
    record = app.vault.db.accepted.get(keys=(acdc.said,))
    assert record.grant == grant.said
    assert record.accepted_at
    if cancel_export:
        assert not target.exists()
        assert 'Credential added; receipt not exported' in dialog.delivery_notice.text()
        assert dialog.admit_button.text() == 'Export receipt'
        monkeypatch.setattr('locksmith.ui.vault.credentials.received.accept_grant.QFileDialog.getSaveFileName',
                            lambda *a, **k: (str(target), 'CESR'))
        dialog._on_admit()
        assert SerderKERI(raw=target.read_bytes()).said == record.admit
    else:
        assert SerderKERI(raw=target.read_bytes()).route == '/ipex/admit'
    assert [row['SAID'] for row in received.table._static_data] == [acdc.said]
    assert app.queued == []
    assert list(app.vault.db.outbox.getTopItemIter()) == []
    assert not app.vault.db.receipts.get((holder.pre, grant.said)).send


def test_grant_review_shows_verified_authority_and_rechecks_a_saved_grant(wallet):
    from locksmith.core import credentialing
    from test_credentialing import _issue, _load_schema

    app = wallet('delegation-review')
    root, agency, agent, holder = [app.hby.makeHab(name=name) for name in ('Root', 'Agency', 'Agent', 'Holder')]
    schema = _load_schema(app, agent)
    unit, issuing_agent = [scheming.Schemer(raw=(Path(__file__).parents[1] / 'assets/schemas/sedi' /
                          f'{name}.json').read_bytes()) for name in ('organizational-unit', 'issuing-agent')]
    for schemer, issuer in ((unit, root), (issuing_agent, agency)):
        app.hby.db.schema.pin((schemer.said,), schemer)
        app.vault.db.issuers.pin((schemer.said,), issuer.pre)
    stamp = '2026-11-10T00:00:00.000000+00:00'
    unit_said = _issue(app, unit, agency, {'unit': 'Licensing', 'issuedDate': stamp}, rules={'l': ''})
    agent_said = _issue(app, issuing_agent, agent,
                        {'issuedDate': stamp, 'role': 'Issuer', 'name': {'value': 'Agent'}},
                        edges={'orgUnit': {'n': unit_said, 's': unit.said, 'o': 'DI2I'}}, rules={'l': ''})
    origin = _issue(app, schema, holder, edges={'authority': {'n': agent_said, 's': issuing_agent.said, 'o': 'I2I'}})
    grant, atc = ipexing.grant(app.vault, agent, origin, holder.pre)
    ipexing.prepare(app.vault, agent, grant, atc)
    parent = QWidget()
    review = AcceptGrantDialog(app, parent, grant.said)
    expected = ['✓ SEDI Organizational Unit\nRoot → Agency', '✓ SEDI Issuing Agent\nAgency → Agent']

    def badges(dialog):
        return [w.text() for w in dialog.findChildren(QLabel) if w.isVisibleTo(dialog) and w.text().startswith('✓')]

    assert badges(review) == expected
    ipexing.admit(app.vault, holder, grant.said)
    saved = ViewIssuedCredentialDialog('', app, origin, received=True)
    assert badges(saved) == expected
    # The agent is authorized through its own credential. A second OR member
    # incorrectly claims the unit delegated directly to the agent.
    alternative = _issue(app, schema, holder, edges={'o': 'OR',
        'agent': {'n': agent_said, 's': issuing_agent.said, 'o': 'I2I'},
        'unit': {'n': unit_said, 's': unit.said, 'o': 'I2I'}})
    alt_grant, atc = ipexing.grant(app.vault, agent, alternative, holder.pre)
    ipexing.prepare(app.vault, agent, alt_grant, atc)
    assert app.vault.exc.complete(alt_grant.said)
    alt_review = AcceptGrantDialog(app, parent, alt_grant.said)
    assert not badges(alt_review)
    assert 'Delegation verification incomplete' in {w.text() for w in alt_review.findChildren(QLabel)}

    revoke = credentialing.RevokeCredentialDoer(app, unit_said)
    doing.Doist(doers=[revoke], limit=1.0, tock=0.03125).do()
    assert credentialing.credential(app.vault, unit_said)['status']['et'] == 'revoked'
    saved = ViewIssuedCredentialDialog('', app, origin, received=True)
    assert not badges(saved)
    assert 'Delegation verification incomplete' in {w.text() for w in saved.findChildren(QLabel)}


def test_disclosure_review_shows_linked_data_and_complete_issuance_offer(wallet):
    from test_credentialing import _load_schema, _issue
    from locksmith.core import credentialing

    app = wallet('linked-disclosure-ui')
    issuer, holder = app.hby.makeHab(name='issuer'), app.hby.makeHab(name='holder')
    schemer = _load_schema(app, issuer)
    terms = {'d': '', 'l': 'Use only for the requested verification.'}
    source = _issue(app, schemer, holder, attributes={'LEI': '254900OPPU84GM83MG36'},
                    authentication='anchor', rules=terms)
    origin = _issue(app, schemer, holder, attributes={'LEI': '5493001KJTIIGC8Y1R12'},
                    authentication='anchor', edges={'source': {'n': source, 's': schemer.said, 'o': 'NI2I'}})
    grant, atc = ipexing.grant(app.vault, issuer, origin, holder.pre)
    ipexing.prepare(app.vault, issuer, grant, atc)
    nodes = exchanging.loadParsedNestedSubstreams(app.hby, grant.said)
    expected = {nest.serder.sad['a']['LEI'] for nest in nodes} | {terms['l']}
    assert len(nodes) == 2
    parent = QWidget()
    parent.app = app
    direct = GrantCredentialDialog(app, parent, origin, schemer.sed['title'], issuer.pre)
    incoming = AcceptGrantDialog(app, parent, grant.said, save=False)
    for dialog in (direct, incoming):
        assert expected <= {label.text() for label in dialog.findChildren(QLabel)}
    from locksmith.ui.vault.credentials.start import StartExchangeDialog
    start = StartExchangeDialog(app, parent, 'Offer', credential_said=origin)
    start.recipient.setCurrentIndex(start.recipient.combo_box.findData(holder.pre))
    assert start.sender.currentData() == issuer.pre
    assert start.recipient.currentData() == holder.pre
    assert not start.error.text()
    assert start.send_button.isEnabled()
    labels = {label.text() for label in start.preview.findChildren(QLabel)}
    assert expected <= labels
    assert origin not in labels
    assert start._issuer_delivery
    assert 'complete credential' in start.offer_explanation.text().lower()

    request = ipexing.start(app.vault, holder, issuer.pre, 'Apply', schema=schemer.said)
    page = CredentialActivityPage(parent)
    page.set_vault_name('linked-disclosure-ui')
    _wait_for(lambda: page._rows)
    row = next(row for row in page._rows if row['root'] == request and row['_actions'])
    page._on_row_action(row, 'Review')
    dialog = page._response_dialog
    _wait_for(lambda: dialog.credential.isEnabled() and dialog.credential.findData(origin) >= 0)
    dialog.credential.setCurrentIndex(dialog.credential.findData(origin))
    assert not dialog.error_label.text()
    assert dialog.send_button.isEnabled()
    labels = {label.text() for label in dialog.findChildren(QLabel)}
    assert expected <= labels
    assert origin not in labels
    assert dialog._disclosure_selection is None
    assert dialog.disclosure_choices.isHidden()
    assert 'complete credential' in dialog.explanation.text().lower()
    selections = dict(dialog._selections)
    assert credentialing.delete_credential(app.vault, source)
    dialog._preview()
    assert 'Cannot prepare disclosure' in dialog.error_label.text()
    assert dialog.disclosure_choices.isHidden()
    assert dialog._selections == selections
    _wait_for(lambda: dialog.error_banner.height() >=
              dialog.error_banner.layout().heightForWidth(dialog.error_banner.width())
              and (dialog.scroll_area.verticalScrollBar().maximum() == 0
                   or dialog.scroll_area.verticalScrollBar().isVisible()))
    assert dialog.error_label.visibleRegion().contains(dialog.error_label.rect())
    assert dialog.send_button.visibleRegion().contains(dialog.send_button.rect())
    assert not dialog.send_button.isEnabled()
    assert not dialog.credential_details.isHidden()
    assert not dialog.create_button.isHidden()
    dialog._max_dialog_height = dialog.height() - dialog.error_banner.height()
    dialog.show_error(dialog.error_label.text())
    _wait_for(lambda: dialog.height() == dialog._max_dialog_height
              and dialog.scroll_area.verticalScrollBar().isVisible()
              and dialog.scroll_area.verticalScrollBar().maximum() > 0)
    dialog.response.setCurrentIndex(dialog.response.combo_box.findData('Spurn'))
    assert dialog.error_banner.height() == 0
    assert dialog.error_label.text() == ''
    assert dialog.send_button.isEnabled()
    assert dialog.scroll_area.verticalScrollBar().maximum() == 0


def test_admit_dialog_retries_same_acknowledgment_and_disconnects_on_close(wallet, monkeypatch):
    app = wallet('admit-delivery-ui')
    issuer, holder = app.hby.makeHab(name='issuer'), app.hby.makeHab(name='holder')
    acdc, _, _ = issue(app, issuer, holder.pre, authentication='signature')
    grant, atc = ipexing.grant(app.vault, issuer, acdc.said, holder.pre)
    ipexing.prepare(app.vault, issuer, grant, atc)
    dialog = AcceptGrantDialog(app=app, parent=QWidget(), grant_said=grant.said, save=False)
    success, errors = [], []
    monkeypatch.setattr(dialog, 'show_success', success.append)
    monkeypatch.setattr(dialog, 'show_error', errors.append)
    dialog.show()
    dialog._on_admit()
    ((said,), record), = app.vault.db.outbox.getTopItemIter()
    assert record.status == 'pending'
    assert dialog.cancel_button.text() == 'Close'
    assert 'retries automatically' in dialog.delivery_notice.text()
    retained = exchanging.serializeMessage(app.hby, said)
    record.status, record.attempts = 'failed', 4
    app.vault.db.outbox.pin((said,), record)
    app.vault.signals.emit_doer_event('Ipex', 'send_failed', {'said': said, 'error': 'No endpoint'})
    assert errors and dialog.admit_button.text() == 'Retry sending'
    assert not dialog.decline_button.isEnabled()
    dialog._on_admit()
    record = app.vault.db.outbox.get((said,))
    assert record.status == 'pending' and record.attempts == 0
    assert exchanging.serializeMessage(app.hby, said) == retained
    assert [keys for keys, _ in app.vault.db.outbox.getTopItemIter()] == [(said,)]
    dialog.close()
    app.vault.signals.emit_doer_event('Ipex', 'transport_submitted', {'said': said})
    assert not success
    # Closing a dialog does not withdraw previously saved delivery permission.
    assert app.vault.db.receipts.get((holder.pre, grant.said)).send
    assert app.vault.db.accepted.get((acdc.said,)).admit == said
    issuer.rotate()
    reopened = AcceptGrantDialog(app=app, parent=QWidget(), grant_said=grant.said, save=False)
    assert not hasattr(reopened, 'grant_error')
    assert reopened.authentication == 'unverified'
    reopened._on_admit()
    assert exchanging.serializeMessage(app.hby, said) == retained
    assert app.vault.db.accepted.get((acdc.said,)).admit == said

    for status in ('submitted', 'blocked'):
        record.status, record.error = status, 'Delivery stopped'
        app.vault.db.outbox.pin((said,), record)
        dialog = AcceptGrantDialog(app, QWidget(), grant.said, save=False)
        success, errors = [], []
        monkeypatch.setattr(dialog, 'show_success', success.append)
        monkeypatch.setattr(dialog, 'show_error', errors.append)
        dialog._on_admit()
        assert bool(success) == (status == 'submitted')
        assert bool(errors) == (status != 'submitted')
        assert dialog.admit_button.isEnabled() == (status == 'blocked')
        assert app.vault.db.outbox.get((said,)).status == status
        dialog.close()


def test_activity_retry_saved_message_after_dialog_close_and_clear_on_vault_switch(wallet, monkeypatch):
    from datetime import timedelta
    from keri.core import kraming
    from keri.help import helping
    app = wallet('saved-delivery-ui')
    issuer, holder = app.hby.makeHab(name='issuer'), app.hby.makeHab(name='holder')
    acdc, _, schemer = issue(app, issuer, holder.pre)
    app.vault.org.update(holder.pre, {'alias': 'Holder'})
    parent = QWidget()
    parent.app = app
    dialog = GrantCredentialDialog(app, parent, acdc.said, schemer.sed['title'], issuer.pre)
    dialog.show()
    dialog.action_button.click()
    ((said,), record), = app.vault.db.outbox.getTopItemIter()
    retained = exchanging.serializeMessage(app.hby, said)
    record.status, record.error, record.retry_at = 'failed', 'No endpoint', 9999999999.0
    app.vault.db.outbox.pin((said,), record)
    dialog.cancel_button.click()
    assert not dialog.isVisible()

    page = CredentialActivityPage(parent)
    page.set_vault_name('saved-delivery-ui')
    _wait_for(lambda: page.table.total_items)
    row, = page.table._static_data
    assert row['Status'] == 'Grant'
    page.table.row_clicked.emit(row)
    page.protocol.toggle_button.click()
    assert page.details.isVisible()
    assert 'No endpoint' in page.details.toPlainText()
    assert page.retry_button.isEnabled()
    page.retry_button.click()
    record = app.vault.db.outbox.get((said,))
    assert record.status == 'pending' and record.retry_at == 0
    assert exchanging.serializeMessage(app.hby, said) == retained
    assert [keys for keys, _ in app.vault.db.outbox.getTopItemIter()] == [(said,)]
    assert page.table._static_data[0]['Status'] == 'Grant'
    assert 'pending' in page.details.toPlainText()

    for status in ('sending', 'submitted', 'blocked'):
        record.status = status
        app.vault.db.outbox.pin((said,), record)
        app.vault.signals.emit_doer_event('Ipex', status, {'said': said})
        _wait_for(lambda: status in page.details.toPlainText())
        assert page.table._static_data[0]['Status'] == 'Grant'
        assert page.table._static_data[0]['_attention'] == (status == 'blocked')
        assert page.retry_button.isEnabled() == (status == 'blocked')

    for missing_route in (True, False):
        record.missing_route = missing_route
        record.error = ('Import its introduction first.' if missing_route else
                        'Network delivery was not authorized')
        app.vault.db.outbox.pin((said,), record)
        page.refresh()
        buttons = [page.response_buttons.itemAt(index).widget().text()
                   for index in range(page.response_buttons.count())]
        assert ('Import delivery details' in buttons) == missing_route
        assert ('Delivery details needed' in page.summary.text()) == missing_route

    incoming, = page.tables[1]._static_data
    page.tables[1].row_action_triggered.emit(incoming, 'Move to history')
    app.hby.cf.put({'kram': {'enabled': True, 'caches': {
        '~': (10000, 300000, 3600000, 86400000, 300000, 3600000, 86400000)}}})
    app.vault.kvy.kramer = kraming.Kramer(db=app.hby.db, cf=app.hby.cf)
    now = helping.fromIso8601(app.hby.db.exns.get((said,)).stamp) + timedelta(days=2)
    monkeypatch.setattr(helping, 'nowUTC', lambda: now)
    app.vault.db.receipts.put((holder.pre, said), GrantReceipt(
        credential=acdc.said, status='interrupted', error='Acceptance preparation interrupted'))
    page.table.add_clicked.emit()
    page._set_direction(1)
    receipt_row, = page.table._static_data
    page.table.row_clicked.emit(receipt_row)
    assert receipt_row['expired'] and receipt_row['Status'] == 'Grant'
    assert receipt_row['_actions'] == ['Resume acceptance']
    assert receipt_row['_attention'] and 'resumed' in receipt_row['_outcome']
    assert 'Move to history' not in page._get_row_actions(receipt_row)[0]
    assert 'Acceptance preparation interrupted' in page.details.toPlainText()
    assert not page.retry_button.isEnabled()

    old_vault = app.vault
    page._repair_route()
    app.vault = wallet('other-delivery-vault').vault
    page.set_vault_name('other-delivery-vault')
    page._repair_dialog.reject()
    assert page._detail_dialog.isHidden()
    assert page.table._static_data == []
    assert said not in page.details.toPlainText()
    page.table.row_action_triggered.emit(row, 'Retry sending')
    old_vault.signals.emit_doer_event('Ipex', 'send_failed', {'said': said})
    assert page.table._static_data == []
    assert old_vault.db.outbox.get((said,)).status == 'blocked'


@pytest.mark.parametrize('store', ['accepted', 'outbox'])
def test_admit_dialog_explains_saved_delivery_after_interrupted_acceptance(wallet, monkeypatch, store):
    app = wallet('interrupted-admit-ui')
    issuer, holder = app.hby.makeHab(name='issuer'), app.hby.makeHab(name='holder')
    acdc, _, _ = issue(app, issuer, holder.pre)
    grant, atc = ipexing.grant(app.vault, issuer, acdc.said, holder.pre)
    ipexing.prepare(app.vault, issuer, grant, atc)
    dialog = AcceptGrantDialog(app, QWidget(), grant.said, save=False)
    monkeypatch.setattr(dialog, 'show_error', lambda message: None)
    with monkeypatch.context() as patch:
        def fail_write(*args, **kwa):
            raise OSError('Temporary write failure')
        patch.setattr(getattr(app.vault.db, store), 'put', fail_write)
        dialog._on_admit()
    said = app.hby.db.erpy.get((grant.said,)).qb64
    retained = exchanging.serializeMessage(app.hby, said)
    assert app.vault.db.receipts.get((holder.pre, grant.said)).send
    assert dialog.cancel_button.text() == 'Close'
    assert not dialog.delivery_notice.isHidden()
    if store == 'outbox':
        assert list(app.vault.db.outbox.getTopItemIter()) == []
        assert 'Acceptance preparation is saved' in dialog.delivery_notice.text()
    else:
        assert 'retries automatically' in dialog.delivery_notice.text()
    dialog._on_admit()
    assert 'retries automatically' in dialog.delivery_notice.text()
    assert app.vault.db.accepted.get((acdc.said,)).admit == said
    assert exchanging.serializeMessage(app.hby, said) == retained
    assert [keys for keys, _ in app.vault.db.outbox.getTopItemIter()] == [(said,)]


def test_activity_archives_one_direction_and_reopens_on_next_reply(ipex_vaults):
    app = ipex_vaults('activity-archive')
    issuer, holder = app.hby.makeHab(name='issuer'), app.hby.makeHab(name='holder')
    acdc, _, _ = issue(app, issuer, holder.pre, authentication='anchor')
    request = ipexing.start(app.vault, holder, issuer.pre, 'Apply', schema=acdc.schema)
    parent = QWidget()
    parent.app = app
    page = CredentialActivityPage(parent)
    page.set_vault_name(app.name)
    _wait_for(lambda: page.tables[1].total_items == 1)
    incoming, = page.tables[1]._static_data
    assert 'Move to history' in page._get_row_actions(incoming)[0]
    page.tables[1].row_action_triggered.emit(incoming, 'Move to history')
    _wait_for(lambda: not page.tables[1]._static_data)
    assert page.tables[0]._static_data[0]['_attention']

    app.close_vault()
    app = parent.app = ipex_vaults('activity-archive')
    page.app = app
    page.set_vault_name(app.name)
    _wait_for(lambda: page.history_tables[1].total_items == 1)
    archived, = page.history_tables[1]._static_data
    assert archived['root'] == request and not archived['_attention']
    assert app.vault.db.outbox.get((request,)) is not None
    assert 'Return to in progress' in page._get_row_actions(archived)[0]
    page.history_tables[1].row_action_triggered.emit(archived, 'Return to in progress')
    _wait_for(lambda: page.tables[1].total_items == 1)
    restored, = page.tables[1]._static_data
    page.tables[1].row_action_triggered.emit(restored, 'Move to history')
    reply = ipexing.respond(app.vault, request, 'Offer', credential_said=acdc.said)
    page.tables[1].row_action_triggered.emit(restored, 'Move to history')  # A menu for the older signed Apply.
    _wait_for(lambda: any(row['_tip'] == reply for row in page.tables[1]._static_data))
    current, = page.tables[1]._static_data
    assert current['messages'][-1].said == reply and current['_attention']
    assert app.vault.db.archived_exchanges.get((request, '1')) is None
    assert not page.history_tables[1]._static_data

    # Missing saved messages also have a local history choice.
    app.vault.db.outbox.pin(('missing-message',), IpexSubmission())
    page.refresh()
    _wait_for(lambda: any(row['root'] == 'missing-message' for row in page.tables[0]._static_data))
    missing = next(row for row in page.tables[0]._static_data if row['root'] == 'missing-message')
    page.tables[0].row_action_triggered.emit(missing, 'Move to history')
    _wait_for(lambda: page.history_tables[0].total_items)
    assert page.history_tables[0]._static_data[0]['problem'] == 'Saved message is missing.'


def test_activity_keep_current_page_during_background_updates(wallet):
    app = wallet('delivery-pages-ui')
    # Retained submissions remain visible even if their native message is missing.
    for index in range(12):
        app.vault.db.outbox.put((f'missing-{index:02}',), IpexSubmission(status='submitted'))
    parent = QWidget()
    parent.app = app
    page = CredentialActivityPage(parent)
    page.set_vault_name('delivery-pages-ui')
    _wait_for(lambda: page.table.total_items == 12)
    page.table.pagination.page_changed.emit(2)
    selected = page.table._current_page_data[0]
    page.table.row_clicked.emit(selected)
    updates = []
    page.attention_changed.connect(updates.append)
    for _ in range(20):
        app.vault.signals.emit_doer_event('Ipex', 'sending', {'said': 'another-message'})
    _wait_for(lambda: updates)
    assert len(updates) == 1 and page.table.current_page == 2
    assert selected['root'] in page.details.toPlainText()
    for index in range(10):
        app.vault.db.outbox.rem((f'missing-{index:02}',))
    page.table.add_clicked.emit()
    _wait_for(lambda: page.table.current_page == 1)
    assert len(page.table._current_page_data) == 2


def test_delivery_update_moves_other_expired_exchanges_to_history(wallet, monkeypatch):
    from datetime import timedelta
    from keri.core import kraming
    from keri.help import helping

    app = wallet('activity-expiration')
    issuer, holder = [app.hby.makeHab(name=name) for name in ('issuer', 'holder')]
    schemer = schema()
    app.hby.db.schema.pin((schemer.said,), schemer)
    app.hby.cf.put({'kram': {'enabled': True, 'caches': {
        '~': (10000, 300000, 3600000, 86400000, 300000, 3600000, 86400000)}}})
    app.vault.kvy.kramer = kraming.Kramer(db=app.hby.db, cf=app.hby.cf)
    requests = [ipexing.start(app.vault, holder, issuer.pre, 'Apply', message=str(i), schema=schemer.said)
                for i in range(2)]
    parent = QWidget()
    parent.app = app
    page = CredentialActivityPage(parent)
    page.set_vault_name(app.hby.name)
    _wait_for(lambda: page.tables[0].total_items == 2)

    now = helping.nowUTC() + timedelta(milliseconds=app.hby.db.kramCTYP.get('~').xl + 1)
    monkeypatch.setattr(helping, 'nowUTC', lambda: now)
    app.vault.signals.emit_doer_event('Ipex', 'sending', {'said': requests[1]})
    _wait_for(lambda: page.history_tables[0].total_items == 2)
    assert all(row['Status'] == 'Expired' and not row['_actions'] for row in page.history_tables[0]._static_data)


def test_activity_review_yields_while_checking_credentials(wallet, qapp, monkeypatch):
    from locksmith.ui.vault.credentials import activity

    app = wallet('activity-many-credentials')
    issuer, holder = [app.hby.makeHab(name=name) for name in ('issuer', 'holder')]
    expected = set()
    for _ in range(8):
        acdc, _, schemer = issue(app, issuer, holder.pre, authentication='signature')
        expected.add(acdc.said)
    requests = [ipexing.start(app.vault, holder, issuer.pre, 'Apply', schema=schemer.said, message=str(index))
                for index in range(8)]
    parent = QWidget()
    parent.app = app
    page = CredentialActivityPage(parent)

    # Make each unit of work consume the slice, independent of CPU speed.
    from itertools import count
    monkeypatch.setattr(activity, 'monotonic', count().__next__)
    page.set_vault_name(app.hby.name)
    assert not page.tables[0].total_items
    heartbeat = []
    QTimer.singleShot(0, lambda: heartbeat.append(page.tables[0].total_items))
    _wait_for(lambda: page.tables[0].total_items == len(requests))
    assert heartbeat == [0]
    request = requests[0]
    row = next(row for row in page._rows if row['root'] == request and row['_actions'])
    page._on_row_action(row, 'Review')
    dialog = page._response_dialog
    assert dialog.isVisible() and not dialog.send_button.isEnabled()
    assert 0 < dialog.credential.count() < len(expected)
    assert dialog.action == 'Offer'
    dialog.response.setCurrentIndex(dialog.response.combo_box.findData('Grant'))
    assert dialog.action == 'Grant' and not dialog.send_button.isEnabled()
    _wait_for(lambda: dialog.credential.isEnabled())
    assert {dialog.credential.itemData(i) for i in range(dialog.credential.count())} == expected
    assert dialog.credential.currentIndex() == -1
    assert app.hby.db.erpy.get((request,)) is None

    dialog.close()
    page._on_row_action(row, 'Review')
    dialog = page._response_dialog
    dialog.close()
    count_at_close = dialog.credential.count()
    QTest.qWait(20)
    assert dialog.credential.count() == count_at_close < len(expected)


@pytest.mark.parametrize('received', [False, True])
def test_inventory_keeps_page_during_updates_and_clamps_after_removal(qapp, monkeypatch, received):
    from locksmith.core import credentialing

    vault = SimpleNamespace(hby=SimpleNamespace(habByPre=lambda pre: None),
                            org=SimpleNamespace(get=lambda pre: None), signals=DoerSignalBridge())
    empty = SimpleNamespace(getTopItemIter=lambda: iter(()))
    vault.db = SimpleNamespace(pending_issuances=empty, bulk=empty)
    titles = ['Other credential'] + [f'Demo {index}' for index in range(5)]
    credentials = [{'sad': {'d': f'credential-{index}', 'i': 'issuer'},
                    'schema': {'title': title}, 'status': {'et': 'authenticated'},
                    'sender': 'issuer', 'recipient': 'holder', 'held': True,
                    'accepted_at': '2026-10-15T12:00:00Z', 'created_at': '2026-10-15T12:00:00Z'}
                   for index, title in enumerate(titles)]
    monkeypatch.setattr(credentialing, 'credentials', lambda *args, **kwargs: credentials)
    parent = QWidget()
    parent.app = SimpleNamespace(vault=vault)
    page = ReceivedCredentialsListPage(parent) if received else IssuedCredentialsListPage(parent)
    page.table.items_per_page = 2
    page.set_vault_name('inventory-pages-ui')
    parent.show()
    page.show()
    qapp.processEvents()
    search = page.table.header.search_input
    search.setText('Demo')
    page.table.pagination.last_page_btn.click()

    def shown_credentials():
        table = page.table.table
        if not table.isVisibleTo(page):
            return []
        return [table.item(row, 0).text() for row in range(table.rowCount())]

    assert shown_credentials() == ['Demo 4']
    from locksmith.ui.toolkit.tables.components import SkewersMenuButton
    menu = page.table.table.cellWidget(0, page.table.table.columnCount() - 1).findChild(SkewersMenuButton)
    assert 'Offer' in menu.actions_list
    if not received:
        assert 'Grant' in menu.actions_list and 'Revoke' not in menu.actions_list
    credentials[-1]['status']['et'] = 'revoked'
    vault.signals.emit_doer_event('RegistrySync', 'registry_loaded', {'changed': False})
    assert 'Offer' in page.table._current_page_data[0]['_actions']
    vault.signals.emit_doer_event('RegistrySync', 'registry_loaded', {'changed': True})
    assert 'Offer' not in page.table._current_page_data[0]['_actions']
    event = ('DeleteReceivedCredential' if received else 'DeleteIssuedCredential', 'credential_deleted')
    vault.signals.emit_doer_event(*event, {})
    assert shown_credentials() == ['Demo 4']
    menu = page.table.table.cellWidget(0, page.table.table.columnCount() - 1).findChild(SkewersMenuButton)
    assert not {'Offer', 'Grant', 'Revoke'} & set(menu.actions_list)
    assert search.text() == 'Demo'
    del credentials[4:]
    vault.signals.emit_doer_event('Ipex', 'transport_submitted', {})
    assert shown_credentials() == ['Demo 4']
    vault.signals.emit_doer_event(*event, {})
    assert shown_credentials() == ['Demo 2']
    credentials.clear()
    vault.signals.emit_doer_event(*event, {})
    assert shown_credentials() == []
    assert page.table.empty_state.isVisibleTo(page)
    assert not page.table.pagination.isVisibleTo(page)


@pytest.mark.parametrize('save', [False, True])
def test_missing_schema_grant_can_be_reviewed_but_cannot_be_accepted(wallet, monkeypatch, save):
    app = wallet('schema-missing-ui')
    issuer, holder = app.hby.makeHab(name='issuer'), app.hby.makeHab(name='holder')
    acdc, _, schemer = issue(app, issuer, holder.pre)
    grant, atc = ipexing.grant(app.vault, issuer, acdc.said, holder.pre)
    ipexing.prepare(app.vault, issuer, grant, atc)
    app.hby.db.schema.rem(keys=(schemer.said,))
    parent = QWidget()
    dialog = AcceptGrantDialog(app=app, parent=parent, grant_said=grant.said, save=save)
    assert dialog.credential_said == acdc.said
    assert any(label.text() == 'Alice' for label in dialog.findChildren(QLabel))
    errors = []
    monkeypatch.setattr(dialog, 'show_error', errors.append)
    dialog._on_admit()
    assert app.vault.db.accepted.get(keys=(acdc.said,)) is None
    assert errors and 'schema' in errors[0].lower()
    assert dialog.admit_button.isEnabled()
    if not save:
        assert dialog.decline_button.isEnabled()
        dialog.decline_button.click()
        reply = app.hby.db.exns.get((app.hby.db.erpy.get((grant.said,)).qb64,))
        assert reply.route == '/ipex/spurn'
        assert app.vault.db.receipts.get((holder.pre, grant.said)) is None


def test_wallet_tables_distinguish_issuee_and_grant_recipient(wallet, monkeypatch):
    from locksmith.core.remoting import identifier_introduction

    app = wallet('optional-issuee-ui')
    subject_app = wallet('subject-presentation-ui')
    issuer, holder = app.hby.makeHab(name='issuer'), app.hby.makeHab(name='holder')
    subject = subject_app.hby.makeHab(name='subject')
    app.vault.mbx.parser.parse(ims=bytearray(identifier_introduction(subject)))
    app.vault.org.replace(subject.pre, {'alias': subject.name})
    credentials = []
    for issuee, authentication in ((holder.pre, 'registry'), (None, 'anchor'), (subject.pre, 'signature')):
        acdc, _, schemer = issue(app, issuer, issuee, authentication=authentication)
        if issuee == subject.pre:
            delivery, atc = ipexing.grant(app.vault, issuer, acdc.said, subject.pre)
            ipexing.prepare(app.vault, issuer, delivery, atc)
            subject_app.hby.db.schema.pin((schemer.said,), schemer)
            for hab in (issuer, holder):
                subject_app.vault.mbx.parser.parse(ims=bytearray(identifier_introduction(hab)))
            subject_app.vault.mbx.parser.parse(ims=bytearray(delivery.raw + atc))
            ipexing.admit(subject_app.vault, subject, delivery.said)
            grant, atc = ipexing.grant(subject_app.vault, subject, acdc.said, holder.pre)
            ipexing.prepare(subject_app.vault, subject, grant, atc)
            app.vault.mbx.parser.parse(ims=bytearray(grant.raw + atc))
        else:
            grant, atc = ipexing.grant(app.vault, issuer, acdc.said, holder.pre)
            ipexing.prepare(app.vault, issuer, grant, atc)
        ipexing.admit(app.vault, holder, grant.said)
        credentials.append(acdc)
    addressed, unaddressed, transferred = credentials
    assert 'i' not in unaddressed.sad['a']
    assert transferred.sad['a']['i'] == subject.pre
    assert len(list(app.vault.db.accepted.getTopItemIter())) == 3
    parent = QWidget()
    parent.app = app
    received = ReceivedCredentialsListPage(parent=parent)
    received.set_vault_name(app.hby.name)
    issued = IssuedCredentialsListPage(parent=parent)
    issued.set_vault_name(app.hby.name)
    received_rows = {row['SAID']: row for row in received.table._static_data}
    issued_rows = {row['SAID']: row for row in issued.table._static_data}
    expected = {acdc.said for acdc in credentials}
    assert set(received_rows) == {addressed.said}
    assert 'Additional copies…' not in received_rows[addressed.said]['_actions']
    assert all('Offer' in row['_actions'] for row in received_rows.values())
    received.inventory.setCurrentIndex(1)
    verified_rows = {row['SAID']: row for row in received.table._static_data}
    assert set(verified_rows) == {unaddressed.said, transferred.said}
    assert all(row['_actions'] == ['View', 'Offer', 'View exchange history', 'Delete']
               for row in verified_rows.values())
    received_rows.update(verified_rows)
    assert set(received_rows) == set(issued_rows) == expected
    assert received_rows[addressed.said]['From'] == issuer.name
    assert received_rows[transferred.said]['From'] == subject.name
    assert issued_rows[addressed.said]['Recipient'] == holder.name
    assert issued_rows[unaddressed.said]['Recipient'] == 'Not specified'
    assert issued_rows[transferred.said]['Recipient'] == subject.name
    details = ViewIssuedCredentialDialog(icon_path='', app=app,
                                         credential_said=unaddressed.said, parent=parent)
    assert details.recipient_field.text() == 'Not specified'
    assert details.status_field.text() == 'Authenticated'
    for rows in (received_rows, issued_rows):
        assert rows[addressed.said]['Status'] == 'Active'
        assert rows[unaddressed.said]['Status'] == rows[transferred.said]['Status'] == 'Authenticated'
    viewed = []
    monkeypatch.setattr(ViewIssuedCredentialDialog, 'open', lambda self: viewed.append(self))
    received._on_row_clicked(received_rows[transferred.said])
    assert viewed[0].credential['recipient'] == holder.pre
    labels = [label.text() for label in viewed[0].findChildren(QLabel)]
    assert 'Credential subject' in labels and 'Received by' in labels
    assert f'Credential subject AID: {subject.pre}' in labels
    assert f'Received by AID: {holder.pre}' in labels
    receipt = app.vault.db.accepted.get((transferred.said,))
    review = AcceptGrantDialog(app, parent, receipt.grant, save=False)
    assert any('Credential subject: subject\nReceived by holder' in label.text()
               for label in review.findChildren(QLabel))
    accepted = app.vault.db.accepted.get(keys=(unaddressed.said,))
    deletion = DeleteReceivedCredentialDialog(schema_name='Native Credential', said=unaddressed.said,
                                             icon_path='', app=app, parent=parent)
    deletion._delete_credential()
    assert app.vault.db.accepted.get(keys=(unaddressed.said,)) is None
    assert app.vault.db.issued.get(keys=(unaddressed.said,)) is not None
    assert app.vault.exc.complete(accepted.grant)
    assert app.vault.exc.complete(accepted.admit)
    assert {row['SAID'] for row in received.table._static_data} == {transferred.said}
    received.inventory.setCurrentIndex(0)
    assert {row['SAID'] for row in received.table._static_data} == {addressed.said}
    issued.set_vault_name(app.hby.name)
    assert {row['SAID'] for row in issued.table._static_data} == expected


@pytest.mark.parametrize('rules', [None, {'d': '', 'l': 'Use only for this verification.'}])
def test_application_defaults_to_direct_delivery_without_terms(wallet, qapp, monkeypatch, rules):
    app = wallet('direct-application-ui')
    issuer, holder = app.hby.makeHab(name='issuer'), app.hby.makeHab(name='holder')
    acdc, _, _ = issue(app, issuer, holder.pre, authentication='anchor', rules=rules)
    other = app.hby.makeHab(name='other subject')
    other_acdc, _, _ = issue(app, issuer, other.pre, authentication='anchor', rules=rules)
    request = ipexing.start(app.vault, holder, issuer.pre, 'Apply', schema=acdc.schema)
    parent = QWidget()
    parent.app = app
    page = CredentialActivityPage(parent)
    page.set_vault_name('direct-application-ui')
    _wait_for(lambda: page.tables[0].total_items)
    page._on_row_action(page.tables[0]._static_data[0], 'Review')
    response = page._response_dialog
    _wait_for(lambda: response.credential.currentData() == acdc.said and response.send_button.isEnabled())
    assert response.credential.currentData() == acdc.said
    assert response.action == ('Offer' if rules else 'Grant')
    assert app.hby.db.erpy.get((request,)) is None  # Default selection does not send.
    if rules:
        return
    assert response.credential.findData(other_acdc.said) >= 0
    assert response.action == 'Grant'
    response.response.setCurrentIndex(response.response.combo_box.findData('Offer'))
    response.response.combo_box.activated.emit(response.response.combo_box.currentIndex())
    _wait_for(lambda: response.credential.isEnabled())
    response.credential.setCurrentIndex(-1)
    response.credential.setCurrentIndex(response.credential.findData(acdc.said))
    assert response.action == 'Offer'  # Keep an explicit choice across credential changes.
    response.response.setCurrentIndex(response.response.combo_box.findData('Grant'))
    _wait_for(response.send_button.isEnabled)
    response.send_button.click()
    _wait_for(lambda: page.tables[1]._static_data[0]['Status'] == 'Grant')
    row, = page.tables[1]._static_data
    assert [exn.route for exn in row['messages']] == ['/ipex/apply', '/ipex/grant']
    assert row['_review'] == 'Review credential'
    errors = []
    monkeypatch.setattr(sys, 'excepthook', lambda kind, error, traceback: errors.append(error))
    page._on_row_action(row, 'Review')
    review = page._response_dialog
    qapp.processEvents()
    assert not errors  # Qt reports slot exceptions through the hook instead of raising.
    assert review.credential_details.toggle_button.isChecked()
    assert review.credential_details.content_area.isVisible()
    assert any(label.text() == 'Alice' and label.isVisible()
               for label in review.credential_details.findChildren(QLabel))
    assert app.vault.db.accepted.get((acdc.said,)) is None
    review.admit_button.click()
    assert app.vault.db.accepted.get((acdc.said,)).grant == row['messages'][-1].said
    _wait_for(lambda: page.tables[1]._static_data[0]['Status'] == 'Admit')
    assert [exn.route for exn in page.tables[1]._static_data[0]['messages']] == [
        '/ipex/apply', '/ipex/grant', '/ipex/admit']


def test_activity_drives_native_negotiation_and_keeps_direction(wallet, tmp_path, monkeypatch):
    app = wallet('activity-negotiation')
    # Exchange bodies must not inherit the identifier's KEL serialization.
    issuer = app.hby.makeHab(name='issuer', kind=kering.Kinds.cesr)
    holder = app.hby.makeHab(name='holder', kind=kering.Kinds.cesr)
    other_subject = app.hby.makeHab(name='other subject')
    acdc, _, _ = issue(app, issuer, other_subject.pre, authentication='anchor')
    parent = QWidget()
    parent.app = app
    page = CredentialActivityPage(parent)
    parent.start_credential_exchange = MethodType(VaultPage.start_credential_exchange, parent)
    parent.show_credential_activity = page.show_exchange
    page.set_vault_name('activity-negotiation')
    attention = []
    page.attention_changed.connect(attention.append)
    received_page = ReceivedCredentialsListPage(parent)
    received_page.request_credential.click()
    composer = parent._credential_exchange_dialog
    composer.selection.setCurrentIndex(composer.selection.combo_box.findData(acdc.schema))
    composer.sender.setCurrentIndex(composer.sender.combo_box.findData(holder.pre))
    composer.recipient.setCurrentIndex(composer.recipient.combo_box.findData(issuer.pre))
    assert composer.registry_notice.isHidden()
    assert not composer.preview.findChildren(QCheckBox)
    composer.send_button.click()
    request, = [exn for _, exn in app.hby.db.exns.getTopItemIter() if exn.route == '/ipex/apply']
    assert composer.isHidden()
    _wait_for(lambda: page.tables[1].total_items and page.stack.currentIndex() == 1)
    assert page._detail_dialog.isHidden() and page._response_dialog is None
    assert ipexing.request_schema(request) == acdc.schema
    assert request.sad['q']['dp'] == [[[acdc.schema, '/', []]]]
    issued, = page.tables[0]._static_data
    received, = page.tables[1]._static_data
    assert issued['To'] == 'holder' and received['From'] == 'issuer'
    assert issued['Status'] == 'Apply' and issued['_attention']
    assert not received['_attention']
    # Details remain available when explicitly opened from Activity or a notification.
    page.show_exchange(request.said, received=True)
    _wait_for(page._detail_dialog.isVisible)
    page._detail_dialog.close()
    page._on_row_action(issued, 'View')
    assert attention[-1]  # Reading is not a decision.
    # Create the requested credential without starting a new exchange or sending it.
    response = page._response_dialog
    assert response.action == 'Offer'
    # An explicit Offer choice remains in place when creation returns.
    response.response.combo_box.activated.emit(response.response.combo_box.currentIndex())
    assert response.credential.currentIndex() == -1
    assert response.send_button.text() == 'Create credential' and response.send_button.isEnabled()
    assert response.create_button.text() == 'Create another credential…'
    assert [response.response.itemData(i) for i in range(response.response.count())] == ['Offer', 'Grant', 'Spurn']
    assert not response.create_button.isHidden()
    assert response.credential.findData(acdc.said) >= 0
    response.send_button.click()
    creation = response._issue_dialog
    assert creation.schema_dropdown.currentData() == acdc.schema
    assert creation.recipient_dropdown.currentData() == holder.pre
    creation._dynamic_field_widgets['nickname']['widget'].setText('Requested credential')
    creation.issue_button.click()
    doing.Doist(doers=app.queued, limit=1.0, tock=0.03125).do()
    _wait_for(lambda: response.credential.currentData() and response.send_button.isEnabled())
    selected_said = response.credential.currentData()
    assert response.send_button.text() == 'Send offer' and response.send_button.isEnabled()
    assert selected_said != acdc.said
    assert app.vault.db.issued.get((selected_said,)) is not None
    assert list(app.hby.db.erpy.getTopItemIter()) == []
    assert len(ipexing.exchanges(app.vault)) == 1
    page._response_dialog.send_button.click()
    offer = app.hby.db.exns.get((app.hby.db.erpy.get((request.said,)).qb64,))
    assert offer.route == '/ipex/offer'
    offer_nodes = exchanging.loadParsedNestedSubstreams(app.hby, offer.said)
    assert [node.serder.said for node in offer_nodes] == [selected_said]
    assert offer.sad['a']['o'] == [selected_said]
    assert b'Requested credential' in offer_nodes[0].serder.raw
    _wait_for(lambda: not page.tables[0]._static_data[0]['_attention'])
    received, = page.tables[1]._static_data
    assert received['Status'] == 'Offer' and received['_actions'] == ['Agree', 'Spurn']
    page._on_row_action(received, 'View')
    assert page._response_dialog.send_button.text() == 'Agree to credential'
    assert any(label.text() == 'Requested credential'
               for label in page._response_dialog.offer_review.findChildren(QLabel))
    page._response_dialog.send_button.click()
    _wait_for(lambda: page.tables[0]._static_data[0]['Status'] == 'Agree')
    issued, = page.tables[0]._static_data
    assert issued['Status'] == 'Agree' and issued['_actions'] == ['Grant', 'Spurn']
    page._on_row_action(issued, 'View')
    _wait_for(lambda: page._response_dialog.credential.currentData() == selected_said)
    page._response_dialog.send_button.click()
    _wait_for(lambda: page.tables[1]._static_data[0]['Status'] == 'Grant')
    received, = page.tables[1]._static_data
    assert received['Status'] == 'Grant' and received['_actions'] == ['Admit']
    grant = received['messages'][-1]
    with pytest.raises(ValueError, match='changed'):
        ipexing.respond(app.vault, offer.said, 'Agree')
    with pytest.raises(ValueError, match='changed'):
        ipexing.respond(app.vault, grant.said, 'Spurn')
    page._on_row_action(received, 'View')
    page._response_dialog.admit_button.click()
    _wait_for(lambda: page.tables[1]._static_data[0]['Status'] == 'Admit')
    received, = page.tables[1]._static_data
    assert received['Status'] == 'Admit' and not received['_attention']
    assert len(received['messages']) == 5
    assert all(exn.kind == kering.Kinds.json for exn in received['messages'])
    assert received['From'] == 'issuer' and page.history_tables[0]._static_data[0]['To'] == 'holder'
    assert not attention[-1]
    assert app.vault.db.accepted.get((selected_said,)).grant == grant.said
    admit = received['messages'][-1]
    record = app.vault.db.outbox.get((admit.said,))
    record.status = 'submitted'
    app.vault.db.outbox.pin((admit.said,), record)
    app.vault.signals.emit_doer_event('Ipex', 'transport_submitted', {'said': admit.said})
    _wait_for(lambda: not page.tables[1]._static_data)
    assert len(page.history_tables[1]._static_data) == 1
    history = page.history_tables[1]
    assert not history.isHidden()
    assert page.active_headings[1].isHidden()
    assert history.table.item(0, history.columns.index('Status')).text() == 'Accepted'
    heading = page.history_headings[1]
    assert heading.isChecked()
    heading.click()
    assert history.isHidden()
    page.refresh()
    assert history.isHidden() and not heading.isChecked()
    heading.click()
    assert not history.isHidden()
    completed, = history._static_data
    assert page._get_row_actions(completed)[0] == ['View exchange', 'View credential']
    page._on_row_action(completed, 'View credential')
    assert page._credential_dialog.credential_said == selected_said
    page._credential_dialog.close()
    page._response_dialog.close()
    # A second exchange for the same credential has its own row and decision.
    second, atc = ipexing.grant(app.vault, issuer, selected_said, holder.pre)
    ipexing.prepare(app.vault, issuer, second, atc)
    _wait_for(lambda: len(page.tables[1]._static_data) == 1)
    assert len(page.history_tables[1]._static_data) == 1
    assert attention[-1]
    row = next(row for row in page.tables[1]._static_data if row['root'] == second.said)
    assert row['_actions'] == ['Admit', 'Spurn']
    page._on_row_action(row, 'View')
    page._response_dialog.decline_button.click()
    _wait_for(lambda: not attention[-1])
    assert app.vault.db.accepted.get((selected_said,)).grant == grant.said
    declined, = page.tables[1]._static_data
    assert declined['Status'] == 'Spurn'  # Still queued for delivery.
    spurn = declined['messages'][-1]
    record = app.vault.db.outbox.get((spurn.said,))
    record.status = 'submitted'
    app.vault.db.outbox.pin((spurn.said,), record)
    page.refresh()
    _wait_for(lambda: not page.tables[1]._static_data)
    assert {row['Status'] for row in page.history_tables[1]._static_data} == {'Admit', 'Spurn'}
    declined_index, declined = next((index, row) for index, row in enumerate(history._current_page_data)
                                   if row['Status'] == 'Spurn')
    assert history.table.item(declined_index, history.columns.index('Status')).text() == 'Declined'
    assert declined['_outcome'] == 'Declined by you.'
    page._on_row_action(declined, 'View exchange')
    assert 'Declined by you.' in page.summary.text()
    page._detail_dialog.close()
    page.set_vault_name('activity-negotiation')
    _wait_for(lambda: not history.isHidden())  # With no active work, history starts expanded.
    page.tables[1]._on_search_changed('declined')
    assert history.total_items == 1
    assert page.tables[1].empty_state.isHidden()
    page.tables[1]._on_search_changed('no-such-exchange')
    assert history.isHidden() and page.history_headings[1].isHidden()
    assert page.tables[1].empty_state.text() == 'No matching exchanges.'
    page.tables[1]._on_search_changed('')
    assert history.total_items == 2 and not history.isHidden()
    with pytest.raises(kering.ValidationError, match='terminal reply'):
        ipexing.admit(app.vault, holder, second.said)
    target = tmp_path / 'declined.cesr'
    target.write_bytes(exchanging.serializeMessage(app.hby, second.said))
    reopened = []
    with monkeypatch.context() as patch:
        patch.setattr(AcceptGrantDialog, 'open', lambda dialog: reopened.append(dialog))
        importer = AcceptCredentialDialog(app, parent)
        importer._admit_credential(str(target))
    assert 'declined' in reopened[0].grant_error
    assert not hasattr(reopened[0], 'admit_button')
    assert app.hby.db.erpy.get((second.said,)).qb64 == spurn.said
    assert app.vault.db.receipts.get((holder.pre, second.said)) is None
    page.refresh()
    _wait_for(lambda: not page.tables[1]._static_data)
    assert {row['Status'] for row in page.history_tables[1]._static_data} == {'Admit', 'Spurn'}
    # Credential history includes all its exchanges, not an arbitrary first match.
    third, atc = ipexing.grant(app.vault, issuer, acdc.said, other_subject.pre)
    ipexing.prepare(app.vault, issuer, third, atc)
    page.show_exchange(selected_said)
    page._set_direction(1)
    assert not page.tables[1]._static_data
    assert len(page.history_tables[1]._static_data) == 2
    assert not page.history_tables[1].isHidden()  # Explicit credential-history navigation opens it.
    page.clear_buttons[1].click()
    _wait_for(lambda: any(row['root'] == third.said for row in page.tables[1]._static_data))
    assert page.tables[1]._static_data[0]['root'] == third.said
    assert len(list(app.vault.db.accepted.getTopItemIter())) == 1


def test_witnessed_acceptance_waits_to_export_receipt_without_sending(wallet, monkeypatch):
    from keri.core import eventing

    app = wallet('witnessed-export')
    issuer, holder = app.hby.makeHab(name='issuer'), app.hby.makeHab(name='holder')
    acdc, proof, _ = issue(app, issuer, holder.pre, authentication='signature')
    grant, atc = native_ipexing.grant(issuer, holder.pre, '', proof, ax=[True])
    ipexing.prepare(app.vault, issuer, grant, atc)
    witness = app.hby.makeHab(name='witness', transferable=False)
    holder.rotate(adds=[witness.pre], toad=1)
    dialog = AcceptGrantDialog(app, QWidget(), grant.said, save=True)
    exported = []
    monkeypatch.setattr(dialog, '_save_admit_to_file', lambda said, stream: exported.append((said, stream)))
    before = holder.kever.sn
    dialog._on_admit()
    consent = app.vault.db.receipts.get((holder.pre, grant.said))
    assert consent.status == 'preparing' and not consent.send
    assert holder.kever.sn == before + 1
    assert not exported and app.vault.db.accepted.get((acdc.said,)) is None
    assert 'Waiting for witnesses' in dialog.admit_button.text()
    assert list(app.vault.db.outbox.getTopItemIter()) == []

    def stalled_receipt(self, pre, sn=None, auths=None):
        while True:
            yield self.tock

    with monkeypatch.context() as patch:
        patch.setattr(ipexing.LocksmithReceiptor, 'receipt', stalled_receipt)
        interrupted = ipexing.SendIpexDoer(app.vault, consent.admit)
        doing.Doist(doers=[interrupted], tock=0.03125, limit=31.0).do()
    assert interrupted.done and not interrupted.deeds
    assert app.vault.db.receipts.get((holder.pre, grant.said)).status == 'interrupted'
    assert not exported and app.vault.db.accepted.get((acdc.said,)) is None
    assert dialog.admit_button.text() == 'Retry acceptance'
    dialog._on_admit()
    assert app.vault.db.receipts.get((holder.pre, grant.said)).admit == consent.admit
    assert holder.kever.sn == before + 1
    assert list(app.vault.db.outbox.getTopItemIter()) == []
    anchor = SerderKERI(raw=holder.msgOwnEvent(sn=before + 1))
    # Match Vault's inbound parser; the fixture's protected local Kevery skips
    # receipts whose witness and controller both belong to this Habery.
    receipts = parsing.Parser(kvy=eventing.Kevery(db=app.hby.db, lax=True, local=False),
                              version=kering.Vrsn_2_0)
    receipts.parse(ims=bytearray(witness.witness(
        anchor, version=kering.Vrsn_2_0, gvrsn=kering.Vrsn_2_0)))
    assert len(app.hby.db.wigs.get((holder.pre, anchor.said))) == 1
    doer = ipexing.SendIpexDoer(app.vault, consent.admit)
    doing.Doist(doers=[doer], tock=0.03125, limit=1.0).do()
    assert doer.done and not doer.deeds
    assert app.vault.db.accepted.get((acdc.said,)).admit == consent.admit
    assert exported == [(consent.admit, exchanging.serializeMessage(app.hby, consent.admit))]
    assert not dialog._listening
    assert list(app.vault.db.outbox.getTopItemIter()) == []
    assert not app.vault.db.receipts.get((holder.pre, grant.said)).send
    assert holder.kever.sn == before + 1
    dialog.close()


def test_anchored_exchange_shows_commitment_before_creating_kel_event(wallet, monkeypatch):
    app = wallet('anchor-consent')
    issuer = app.hby.makeHab(name='issuer')
    holder = app.hby.makeHab(name='holder', estOnly=True)
    acdc, proof, _ = issue(app, issuer, holder.pre, authentication='anchor')
    parent = QWidget()
    parent.app = app
    page = CredentialActivityPage(parent)
    page.set_vault_name('anchor-consent')
    offer, atc = native_ipexing.offer(issuer, '', proof, recp=holder.pre, ax=[True],
                                     modifiers={'dp': [[[acdc.schema, '/', []]]]})
    ipexing.prepare(app.vault, issuer, offer, atc)
    page.refresh()

    for action, hab in (('Agree', holder), ('Grant', issuer), ('Admit', holder)):
        _wait_for(lambda: any(action in row['_actions'] for row in page._rows))
        row = next(row for row in page._rows if action in row['_actions'])
        prior = row['messages'][-1]
        sn = hab.kever.sn
        with monkeypatch.context() as patch:
            patch.setattr(hab.kever, 'wits', [issuer.pre if hab is holder else holder.pre])
            page._on_row_action(row, action)
            dialog = page._response_dialog
            button = dialog.admit_button if action == 'Admit' else dialog.send_button
            assert not dialog.anchor_notice.isHidden()
            assert 'permanent commitment' in dialog.anchor_notice.text()
            assert button.isEnabled()
            assert hab.kever.sn == sn
            assert app.hby.db.erpy.get((prior.said,)) is None
            assert list(app.vault.db.receipts.getTopItemIter()) == []
            dialog.close()

        page._on_row_action(row, action)
        dialog = page._response_dialog
        button = dialog.admit_button if action == 'Admit' else dialog.send_button
        assert not dialog.anchor_notice.isHidden()
        assert 'permanent commitment' in dialog.anchor_notice.text()
        assert ('rotates your keys' in dialog.anchor_notice.text()) == hab.kever.estOnly
        assert hab.kever.sn == sn  # Opening the review does not anchor.
        button.click()
        assert hab.kever.sn == sn + 1
        assert app.hby.db.erpy.get((prior.said,)) is not None
        dialog.close()
        page.refresh()

    # An already prepared acknowledgment is recovered without anchoring again.
    with monkeypatch.context() as patch:
        patch.setattr(holder.kever, 'wits', [issuer.pre])
        sn = holder.kever.sn
        saved, _ = ipexing.admit(app.vault, holder, prior.said, send=True)
        assert holder.kever.sn == sn
        app.vault.db.receipts.rem((holder.pre, prior.said))
        app.vault.db.accepted.rem((acdc.said,))
        recovered, _ = ipexing.admit(app.vault, holder, prior.said, send=True)
        assert recovered.said == saved.said and holder.kever.sn == sn


@pytest.mark.parametrize('preview', [False, True])
def test_grant_matches_requested_schema_and_previewed_origin(wallet, preview):
    app = wallet('schema-fulfillment')
    issuer, holder = app.hby.makeHab(name='issuer'), app.hby.makeHab(name='holder')
    first, first_proof, expected = issue(app, issuer, holder.pre, authentication='anchor')
    second, second_proof, _ = issue(app, issuer, holder.pre, authentication='anchor')
    other_schema = schema()
    app.hby.db.schema.pin((other_schema.said,), other_schema)

    for requested in (other_schema.said, expected.said):
        request, atc = native_ipexing.apply(holder, issuer.pre, '',
                                           modifiers={'dp': [[[requested, '/', []]]]})
        ipexing.prepare(app.vault, holder, request, atc)
        offer, atc = native_ipexing.offer(issuer, '',
            acdcmap(israid=issuer.pre, uuid='', schema=first.schema, attribute='') if preview else first_proof,
            artifacts=[] if preview else None, apply=request)
        ipexing.prepare(app.vault, issuer, offer, atc)
        agree, atc = native_ipexing.agree(holder, '', offer)
        ipexing.prepare(app.vault, holder, agree, atc)
        grant, atc = native_ipexing.grant(issuer, holder.pre, '', second_proof, agree=agree)
        assert (offer.sad['a']['o'] == [first.said]) is not preview
        assert grant.sad['a']['o'] == [second.said]
        malformed = grant.sad
        malformed['a'] = 'invalid'
        assert not app.vault.exc.routes['/ipex/grant'].verify(SerderKERI(sad=malformed, makify=True))
        if requested != expected.said or not preview:
            with pytest.raises(kering.ValidationError, match='protocol verification'):
                ipexing.prepare(app.vault, issuer, grant, atc)
            assert not app.vault.exc.complete(grant.said)
            assert app.hby.db.exns.get((grant.said,)) is None
            with pytest.raises(kering.ValidationError):
                ipexing.admit(app.vault, holder, grant.said, send=True)
            assert app.vault.db.accepted.get((second.said,)) is None
            assert app.vault.db.receipts.get((holder.pre, grant.said)) is None
            assert app.hby.db.erpy.get((grant.said,)) is None
            if requested == expected.said:
                grant, atc = native_ipexing.grant(issuer, holder.pre, '', first_proof, agree=agree)
                ipexing.prepare(app.vault, issuer, grant, atc)
                assert app.vault.exc.complete(grant.said)
        else:
            ipexing.prepare(app.vault, issuer, grant, atc)
            assert app.vault.exc.complete(grant.said)
            admit, _ = ipexing.admit(app.vault, holder, grant.said, send=True)
            assert app.vault.db.accepted.get((second.said,)).admit == admit.said


@pytest.mark.parametrize('metadata', [False, True])
def test_offer_review_accepts_reference_and_metadata(wallet, metadata):
    app = wallet('offer-review-variants')
    issuer, holder = app.hby.makeHab(name='issuer'), app.hby.makeHab(name='holder')
    acdc, proof, _ = issue(app, issuer, holder.pre, authentication='anchor')
    origin = acdcmap(israid=issuer.pre, uuid='', schema=acdc.schema,
                     attribute='') if metadata else proof
    offer, atc = native_ipexing.offer(issuer, 'Sender claims a phone number', origin, recp=holder.pre,
                                    artifacts=[] if metadata else None,
                                    modifiers={'dp': [[[acdc.schema, '/', []]]]})
    ipexing.prepare(app.vault, issuer, offer, atc)
    parent = QWidget()
    parent.app = app
    page = CredentialActivityPage(parent)
    page.set_vault_name('offer-review-variants')
    _wait_for(lambda: page.tables[1].total_items)
    page._on_row_action(page.tables[1]._static_data[0], 'Agree')
    review = page._response_dialog
    assert review.send_button.isEnabled() and review.send_button.text() == 'Request credential'
    labels = review.offer_review.findChildren(QLabel)
    visible = {label.text() for label in labels if label.isVisible()}
    assert 'The sender may share the whole credential.' in visible
    assert any(label.isVisible() and label.text() == 'issuer is offering to share with holder'
               for label in review.findChildren(QLabel))
    assert issuer.pre not in visible and holder.pre not in visible
    note = next(label for label in labels if label.text() == 'Sender claims a phone number')
    assert not note.isVisible()
    layout = review.offer_review.layout()
    summary, identifiers, supporting, sender_note = [layout.itemAt(i).widget() for i in range(layout.count())]
    assert 'The sender may share the whole credential.' in {label.text() for label in summary.findChildren(QLabel)}
    sections = (identifiers, supporting, sender_note)
    assert [section.toggle_button.text().strip() for section in sections] == [
        'Identifier details', 'Supporting details', 'Sender’s note']
    assert all(section.isVisible() and not section.toggle_button.isChecked() for section in sections)
    identifiers.toggle_button.click()
    assert {issuer.pre, holder.pre} <= {label.text() for label in labels if label.isVisible()}
    assert not note.isVisible() and not supporting.toggle_button.isChecked()
    supporting.toggle_button.click()
    if metadata:
        assert review.error_banner.height() == 0
        assert 'Fields defined by schema' not in visible
        assert any(label.isVisible() and label.text() == 'Date, Nickname' for label in labels)
    assert not note.isVisible()
    sender_note.toggle_button.click()
    assert note.isVisible()
    assert not any('Alice' in label.text() for label in labels)
    assert review.decline_button.isEnabled()
    review.send_button.click()
    agree = app.hby.db.erpy.get((offer.said,)).qb64
    grant = ipexing.respond(app.vault, agree, 'Grant', credential_said=acdc.said)
    received, = exchanging.loadParsedNestedSubstreams(app.hby, grant)
    assert received.serder.sad == acdc.sad


def test_schema_application_keeps_selected_schema_and_rejects_vault_switch(wallet, monkeypatch):
    app, other = wallet('schema-apply'), wallet('schema-apply-other')
    issuer, holder = app.hby.makeHab(name='issuer'), app.hby.makeHab(name='holder')
    alternate = app.hby.makeHab(name='alternate sender')
    acdc, _, _ = issue(app, issuer, holder.pre, authentication='anchor')
    parent = QWidget()
    parent.app = app
    parent.start_credential_exchange = MethodType(VaultPage.start_credential_exchange, parent)
    opened = []
    parent.show_credential_activity = opened.append
    page = SchemaListPage(parent)
    page._on_row_action({'SAID': acdc.schema}, 'Request credential')
    composer = parent._credential_exchange_dialog
    assert composer.selection.currentData() == acdc.schema
    assert not composer.selection.isEnabled()
    composer.sender.setCurrentIndex(composer.sender.combo_box.findData(holder.pre))
    assert composer.recipient.combo_box.findData(holder.pre) == -1
    composer.recipient.setCurrentIndex(composer.recipient.combo_box.findData(issuer.pre))
    composer.sender.setCurrentIndex(composer.sender.combo_box.findData(alternate.pre))
    assert composer.recipient.currentData() == issuer.pre
    assert composer.recipient.combo_box.findData(holder.pre) >= 0
    composer.sender.setCurrentIndex(composer.sender.combo_box.findData(issuer.pre))
    assert composer.recipient.currentData() is None
    assert composer.recipient.combo_box.findData(issuer.pre) == -1
    assert not composer.send_button.isEnabled()
    composer.sender.setCurrentIndex(composer.sender.combo_box.findData(holder.pre))
    composer.recipient.setCurrentIndex(composer.recipient.combo_box.findData(issuer.pre))
    assert composer.send_button.isEnabled()
    with monkeypatch.context() as patch:
        def missing_peer(*args, **kwargs):
            raise ipexing.MissingRouteError('Import the recipient introduction')
        patch.setattr(ipexing, '_require_route', missing_peer)
        composer._check_route()
        assert composer.repair_button.isVisible() and not composer.send_button.isEnabled()
        composer.repair_button.click()
        assert composer.isHidden() and composer._repair_dialog.isVisible()
        composer._repair_dialog.reject()
        assert composer.isVisible()
        assert composer.selection.currentData() == acdc.schema
        assert composer.recipient.currentData() == issuer.pre
        def missing_local(*args, **kwargs):
            raise kering.ConfigurationError('This identifier cannot receive replies. Configure a receiving mailbox.')
        patch.setattr(ipexing, '_require_route', missing_local)
        composer._check_route()
        assert composer.repair_button.isHidden() and not composer.send_button.isEnabled()
        assert 'cannot receive replies' in composer.error.text()
    composer._check_route()
    app.vault = other.vault
    composer.send_button.click()
    assert 'closed' in composer.error.text()
    assert composer.isVisible()
    assert opened == []
    assert not list(other.vault.db.outbox.getTopItemIter())


@pytest.mark.parametrize('schema_source,stale', [
    ('bundled', 'answered'), ('imported', 'expired'), ('custom', 'pruned')])
def test_activity_receives_verified_remote_request_and_clears_stale_response(
        wallet, monkeypatch, tmp_path, qapp, stale, schema_source):
    from datetime import timedelta
    from keri.core import kraming
    from keri.help import helping
    from locksmith.core.remoting import identifier_introduction
    app, remote = wallet('activity-local'), wallet('activity-remote')
    issuer = app.hby.makeHab(name='issuer')
    holder = remote.hby.makeHab(name='holder')
    app.hby.cf.put({'kram': {'enabled': True, 'caches': {
        '~': (10000, 300000, 3600000, 86400000, 300000, 3600000, 86400000)}}})
    kramer = app.vault.kvy.kramer = kraming.Kramer(db=app.hby.db, cf=app.hby.cf)
    # Import the public key history and delivery details, then the signed request.
    app.vault.mbx.parser.parse(ims=bytearray(identifier_introduction(holder)), version=kering.Vrsn_2_0)
    parent = QWidget()
    parent.app = app
    page = CredentialActivityPage(parent)
    page.set_vault_name('activity-local')
    schemer = schema(composed=True)
    if schema_source == 'bundled':
        monkeypatch.setattr('locksmith.core.credentialing.builtin_schemas',
                            lambda: {schemer.said: schemer})
    elif schema_source == 'imported':
        app.hby.db.schema.pin((schemer.said,), schemer)
    request, atc = native_ipexing.apply(holder, issuer.pre, 'Need a credential',
                                      modifiers={'dp': [[[schemer.said, '/', []]]]})
    app.vault.mbx.parser.parse(ims=bytearray(request.raw + atc), version=kering.Vrsn_2_0)
    _wait_for(lambda: page.tables[0].total_items)
    row, = page.tables[0]._static_data
    assert row['Status'] == 'Apply' and row['_attention']
    assert not page.tables[1]._static_data
    page._on_row_action(row, 'View')
    response = page._response_dialog
    assert response.send_button.text() == 'Create credential' and response.send_button.isEnabled()
    assert response.credential_field.isHidden() and response.create_button.isHidden()
    assert response.error_banner.height() == 0
    assert app.vault.db.issuers.get((schemer.said,)) is None
    assert bool(app.hby.db.schema.get((schemer.said,))) == (schema_source == 'imported')
    from PySide6.QtCore import QEvent, QObject
    shown = []

    class DialogShows(QObject):
        def eventFilter(self, watched, event):
            if (event.type() == QEvent.Type.Show
                    and isinstance(watched, (AddSchemaDialog, IssueCredentialDialog, type(response)))):
                shown.append(watched)
            return False

    shows = DialogShows(response)
    qapp.installEventFilter(shows)
    response.send_button.click()
    setup = response._schema_dialog
    assert setup.isVisible() == (schema_source == 'custom')
    assert setup.issuer_dropdown.currentData() == issuer.pre
    assert not setup.issuer_dropdown.isEnabled()
    if schema_source == 'custom':
        setup.cancel_button.click()
        assert response.isVisible()
        assert app.hby.db.schema.get((schemer.said,)) is None
        assert app.vault.db.issuers.get((schemer.said,)) is None
        response.send_button.click()
        setup = response._schema_dialog
        setup.file_radio.setChecked(True)
        source = tmp_path / 'schema.json'
        wrong = schema()
        source.write_bytes(wrong.raw)
        setup.file_path_field.setText(str(source))
        setup.load_button.click()
        doing.Doist(doers=app.queued, limit=1.0, tock=0.03125).do()
        assert 'does not match' in setup.error_label.text()
        assert app.hby.db.schema.get((wrong.said,)) is None
        assert not list(app.vault.db.issuers.getTopItemIter())
        app.queued.clear()
        source.write_bytes(schemer.raw)
        setup.load_button.click()
    doing.Doist(doers=app.queued, limit=1.0, tock=0.03125).do()
    app.queued.clear()
    assert app.hby.db.schema.get((schemer.said,)).said == schemer.said
    assert app.vault.db.issuers.get((schemer.said,)) == issuer.pre
    creation = response._issue_dialog
    qapp.removeEventFilter(shows)
    if schema_source != 'custom':
        assert shown == [creation]
    assert creation.schema_dropdown.currentData() == schemer.said
    assert creation.recipient_dropdown.currentData() == holder.pre
    assert not list(app.vault.db.issued.getTopItemIter())
    assert not list(app.vault.db.outbox.getTopItemIter())
    if stale == 'answered':
        creation.cancel_button.click()
        assert response.isVisible() and response.send_button.isEnabled()
        response.send_button.click()
        creation = response._issue_dialog
    initial_height = response.height()
    creation._dynamic_field_widgets['nickname']['widget'].setText('Demo')
    creation.issue_button.click()
    doing.Doist(doers=app.queued, limit=1.0, tock=0.03125).do()
    _wait_for(lambda: response.isVisible() and response.send_button.isEnabled())
    assert not response.create_button.isVisible()
    if stale == 'answered':
        _wait_for(lambda: response.height() > initial_height
                  and response.scroll_area.verticalScrollBar().maximum() == 0)
        collapsed_height = response.height()
        response.credential_details.toggle_button.click()
        _wait_for(lambda: response.height() > collapsed_height)
        scrollbar = response.scroll_area.verticalScrollBar()
        _wait_for(lambda: scrollbar.maximum() == 0 or scrollbar.isVisible())
        response.scroll_area.ensureWidgetVisible(response.create_button)
        _wait_for(lambda: response.create_button.visibleRegion().contains(response.create_button.rect()))
        assert response.send_button.visibleRegion().contains(response.send_button.rect())
        assert response.height() <= response.screen().availableGeometry().height()
        expanded_height = response.height()
        response.credential_details.toggle_button.click()
        _wait_for(lambda: response.height() < expanded_height
                  and not response.create_button.isVisible()
                  and (scrollbar.maximum() == 0 or scrollbar.isVisible()))
        assert response.send_button.visibleRegion().contains(response.send_button.rect())
    response.close()
    page._on_row_action(row, 'Offer')
    old_dialog = page._response_dialog
    if stale == 'answered':
        # A valid reply arrives through another local action while review is open.
        ipexing.respond(app.vault, request.said, 'Spurn', 'Already answered')
        old_dialog.send_button.click()
        assert 'changed' in old_dialog.error_label.text()
        assert old_dialog.disclosure_choices.isHidden()
        assert not old_dialog.send_button.isEnabled()
        assert not old_dialog.create_button.isEnabled()
        assert not old_dialog.decline_button.isEnabled()
        _wait_for(lambda: old_dialog.error_banner.height() >=
                  old_dialog.error_banner.layout().heightForWidth(old_dialog.error_banner.width())
                  and (old_dialog.scroll_area.verticalScrollBar().maximum() == 0
                       or old_dialog.scroll_area.verticalScrollBar().isVisible()))
    else:
        deadline = helping.fromIso8601(request.stamp) + timedelta(milliseconds=app.hby.db.kramCTYP.get('~').xl)
        monkeypatch.setattr(helping, 'nowUTC', lambda: deadline)
        assert ipexing.expiry_error(app.vault, request) is None
        assert 'Offer' in ipexing.responses(app.vault, request)
        now = deadline + timedelta(milliseconds=1)
        monkeypatch.setattr(helping, 'nowUTC', lambda: now)
        if stale == 'pruned':
            kramer._pruneExchanges(now.timestamp() * 1000)
            assert not list(app.hby.db.kramTMSC.getTopItemIter())
            assert app.hby.db.kramXDT.get((request.said,)) is None
        old_dialog.send_button.click()
        assert 'request has expired' in old_dialog.error_label.text()
        assert 'Ask the requester' in old_dialog.error_label.text()
        _wait_for(lambda: old_dialog.error_banner.height() >=
                  old_dialog.error_banner.layout().heightForWidth(old_dialog.error_banner.width())
                  and (old_dialog.scroll_area.verticalScrollBar().maximum() == 0
                       or old_dialog.scroll_area.verticalScrollBar().isVisible()))
        assert not old_dialog.send_button.isEnabled()
        assert not old_dialog.create_button.isEnabled()
        assert old_dialog.error_label.visibleRegion().contains(old_dialog.error_label.rect())
        assert old_dialog.send_button.visibleRegion().contains(old_dialog.send_button.rect())
        assert old_dialog.height() <= old_dialog.screen().availableGeometry().height()
        assert ipexing.responses(app.vault, request) == []
        assert not page.tables[0]._static_data
        history = page.history_tables[0]
        expired_row, = history._static_data
        assert history.table.item(0, history.columns.index('Status')).text() == 'Expired'
        assert expired_row['_actions'] == [] and not expired_row['_attention']
        assert 'Return to in progress' not in page._get_row_actions(expired_row)[0]
        page._on_row_action(expired_row, 'View')
        assert 'Ask the requester' in page.summary.text()
        assert page.response_buttons.count() == 0 and page.retry_button.isHidden()
        assert page._detail_dialog.scroll_area.verticalScrollBar().maximum() == 0
        assert not list(app.vault.db.outbox.getTopItemIter())
        ((credential_said,), credential), = app.vault.db.issued.getTopItemIter()
        before = issuer.kever.sn
        with pytest.raises(kering.ValidationError, match='request has expired'):
            ipexing.respond(app.vault, request.said, 'Offer', credential_said=credential_said)
        offer, atc = native_ipexing.offer(issuer, '', credential.stream.encode(), apply=request)
        with pytest.raises(kering.ValidationError, match='request has expired'):
            ipexing.prepare(app.vault, issuer, offer, atc)
        assert issuer.kever.sn == before
        assert app.hby.db.erpy.get((request.said,)) is None
        fresh, atc = native_ipexing.apply(holder, issuer.pre, '', modifiers=request.sad['q'])
        app.vault.mbx.parser.parse(ims=bytearray(fresh.raw + atc), version=kering.Vrsn_2_0)
        sent = ipexing.respond(app.vault, fresh.said, 'Offer', credential_said=credential_said)
        assert app.vault.exc.complete(sent)
        assert len(list(app.vault.db.issued.getTopItemIter())) == 1
    assert len(list(app.vault.db.outbox.getTopItemIter())) == 1
    app.vault = remote.vault
    page.set_vault_name('activity-remote')
    old_dialog.send_button.click()
    assert not list(remote.vault.db.outbox.getTopItemIter())


def test_activity_sends_saved_admit_with_consent_and_original_bytes(wallet):
    app = wallet('activity-saved-admit')
    issuer, holder = app.hby.makeHab(name='issuer'), app.hby.makeHab(name='holder')
    acdc, _, _ = issue(app, issuer, holder.pre)
    grant, atc = ipexing.grant(app.vault, issuer, acdc.said, holder.pre)
    ipexing.prepare(app.vault, issuer, grant, atc)
    admit, _ = ipexing.admit(app.vault, holder, grant.said, send=False)
    original = exchanging.serializeMessage(app.hby, admit.said)
    parent = QWidget()
    parent.app = app
    page = CredentialActivityPage(parent)
    page.set_vault_name('activity-saved-admit')
    _wait_for(lambda: page.tables[1].total_items)
    row, = page.tables[1]._static_data
    page._on_row_action(row, 'View')
    page.messages.setCurrentIndex(page.messages.findData(admit.said))
    assert page.retry_button.text() == 'Send acknowledgment'
    assert not row['_attention']
    assert not list(app.vault.db.outbox.getTopItemIter())
    page.retry_button.click()
    assert app.vault.db.receipts.get((holder.pre, grant.said)).send
    assert app.vault.db.outbox.get((admit.said,)).status == 'pending'
    assert exchanging.serializeMessage(app.hby, admit.said) == original


@pytest.mark.parametrize(('reply', 'action', 'outcome'), [
    (True, 'Offer', 'send'), (False, 'Offer', 'send'), (True, 'Offer', 'close'),
    (False, 'Offer', 'error'), (False, 'Offer', 'stale'),
    (True, 'Grant', 'send'), (True, 'Grant', 'close'), (True, 'Grant', 'error'),
])
def test_send_waits_for_registry(wallet, qapp, registry_service, reply, action, outcome):
    from locksmith.core.registries import RegistryEvidenceDoer
    from locksmith.ui.vault.credentials.start import StartExchangeDialog

    app = wallet('waiting-offer')
    issuer = app.hby.makeHab(name='issuer')
    holder = app.hby.makeHab(name='holder')
    acdc, _, _ = issue(app, issuer, holder.pre)
    regk = acdc.sad['rd']
    url, service, _ = registry_service
    observer_unavailable = outcome == 'error'

    def respond(method, path, body):
        if path == '/ingest':
            return 200, json.dumps({'accepted': {regk: 2}}).encode()
        if method == 'PUT':
            return 204, b''
        return (503, b'') if observer_unavailable else (200, app.vault.rgy.store.cloneTel(regk))

    service['respond'] = respond
    app.hby.cf.put({'registries': {'observer': url, 'registrar': url}})
    parent = QWidget()
    parent.app = app
    if reply:
        apply = ipexing.start(app.vault, holder, issuer.pre, 'Apply', schema=acdc.schema)
        if action == 'Grant':
            offer = ipexing.respond(app.vault, apply, 'Offer', credential_said=acdc.said)
            ipexing.respond(app.vault, offer, 'Agree')
        page = CredentialActivityPage(parent)
        page.set_vault_name('waiting-offer')
        _wait_for(lambda: page.tables[0].total_items)
        page._on_row_action(page.tables[0]._static_data[0], action)
        dialog = page._response_dialog
        dialog.credential.setCurrentIndex(dialog.credential.findData(acdc.said))
    else:
        dialog = StartExchangeDialog(app, parent, 'Offer', credential_said=acdc.said)
        dialog.open()
        dialog.recipient.setCurrentIndex(dialog.recipient.combo_box.findData(holder.pre))

    worker = app.vault.registry_evidence = RegistryEvidenceDoer(app.vault)

    def sent():
        return [exn for _, exn in app.hby.db.exns.getTopItemIter() if exn.route == '/ipex/' + action.lower()]

    dialog.send_button.click()
    assert dialog.send_button.text() == 'Checking observer…'
    assert not dialog.send_button.isEnabled() and not sent()
    if outcome == 'close':
        dialog.close()
    runner = doing.Doist(doers=[worker], tyme=monotonic(), tock=0)
    runner.enter()
    def until(condition):
        deadline = monotonic() + 10
        while not condition() and monotonic() < deadline:
            _advance(runner, qapp)
        assert condition()

    try:
        if outcome == 'stale':
            # A completed check that leaves the evidence stale returns control instead of waiting again.
            worker.ensure = lambda regk, hab: False
            until(lambda: 'Waiting for a current observer' in dialog.error.text())
            assert dialog.send_button.isEnabled() and dialog.send_button.text() == 'Send offer'
            assert dialog.registry_wait.pending is None and not sent()
            del worker.ensure
            dialog.send_button.click()
        if outcome == 'error':
            error_label = dialog.error_label if reply else dialog.error
            until(lambda: '503' in error_label.text())
            assert dialog.send_button.isEnabled() and not sent()
            observer_unavailable = False
            dialog.send_button.click()
            assert not dialog.send_button.isEnabled()
        if outcome == 'close':
            until(lambda: worker.published(regk) and worker.ensure(regk, issuer))
            qapp.processEvents()
            assert not sent()
        else:
            until(dialog.isHidden)
            message, = sent()
            assert message.sad['a']['o'] == [acdc.said] and message.sad['ri'] == holder.pre
    finally:
        runner.exit()


@pytest.mark.parametrize('rules', [None, {'d': '', 'l': 'Use only for this test <not markup>.'}])
def test_offer_first_uses_reference_and_hides_completed_delivery_controls(wallet, qapp, rules):
    app = wallet('offer-first-ui')
    proxy = app.hby.makeHab(name='aaa-unrelated')
    issuer = app.hby.makeHab(name='issuer', kind=kering.Kinds.cesr)
    holder = app.hby.makeHab(name='holder', kind=kering.Kinds.cesr)
    acdc, _, _ = issue(app, issuer, holder.pre, authentication='anchor', rules=rules)
    issue(app, issuer, holder.pre, authentication='anchor', rules=rules)
    parent = QWidget()
    parent.app = app
    page = CredentialActivityPage(parent)
    parent.start_credential_exchange = MethodType(VaultPage.start_credential_exchange, parent)
    parent.show_credential_activity = page.show_exchange
    page.set_vault_name('offer-first-ui')
    inventory = IssuedCredentialsListPage(parent)
    inventory._on_row_action({'SAID': acdc.said}, 'Offer')
    composer = parent._credential_exchange_dialog
    assert composer.sender.currentData() == issuer.pre
    assert composer.recipient.combo_box.findData(issuer.pre) == -1
    composer.sender.setCurrentIndex(composer.sender.combo_box.findData(proxy.pre))
    composer.recipient.setCurrentIndex(composer.recipient.combo_box.findData(holder.pre))
    assert composer.selection.currentData() == acdc.said
    assert not composer.selection.isEnabled()
    composer.send_button.click()
    offer, = [exn for _, exn in app.hby.db.exns.getTopItemIter() if exn.route == '/ipex/offer']
    assert offer.pre == proxy.pre
    assert composer.isHidden()
    _wait_for(lambda: page.tables[1].total_items and page.stack.currentIndex() == 0)
    assert page._detail_dialog.isHidden() and page._response_dialog is None
    assert not exchanging.loadParsedNestedSubstreams(app.hby, offer.said)
    assert offer.sad['a']['o'] == [acdc.said]
    page._on_row_action(page.tables[1]._static_data[0], 'Agree')
    review = page._response_dialog
    assert review.send_button.isEnabled(), review.error_label.text()
    assert review.offer_review.isVisible()
    labels = [label.text() for label in review.offer_review.findChildren(QLabel)]
    assert acdc.said not in labels
    assert any('Native Credential' in label for label in labels)
    assert 'issuer' not in labels
    assert (rules['l'] if rules else 'No rules attached.') not in labels
    assert not any('Alice' in label for label in labels)
    page._response_dialog.send_button.click()
    _wait_for(lambda: page.tables[0]._static_data[0]['Status'] == 'Agree')
    row, = page.tables[0]._static_data
    page._on_row_action(row, 'Grant')
    review = page._response_dialog
    _wait_for(lambda: review.credential.currentData() == acdc.said)
    assert not review.credential.isEnabled()
    assert review.credential.currentData() == acdc.said
    assert not review.preview.isVisible()
    review.credential_details.toggle_button.setChecked(True)  # Accessible activation changes the checked state.
    qapp.processEvents()
    assert review.preview.isVisible()
    assert any(label.text() == 'Alice' for label in review.preview.findChildren(QLabel))
    page._response_dialog.send_button.click()
    grant, = [exn for _, exn in app.hby.db.exns.getTopItemIter() if exn.route == '/ipex/grant']
    assert grant.pre == proxy.pre
    assert ipexing.grant_credential(app.vault, grant.said).israid == issuer.pre
    _wait_for(lambda: page.tables[1]._static_data[0]['Status'] == 'Grant')
    page._on_row_action(page.tables[1]._static_data[0], 'Admit')
    page._response_dialog.admit_button.click()
    _wait_for(lambda: page.tables[1]._static_data[0]['Status'] == 'Admit')
    row, = page.tables[1]._static_data
    admit = row['messages'][-1]
    record = app.vault.db.outbox.get((admit.said,))
    for status in ('failed', 'blocked'):
        record.status = status
        app.vault.db.outbox.pin((admit.said,), record)
        page.refresh()
        assert page.tables[1]._static_data[0]['_attention']
        assert not page.history_tables[1]._static_data
    record.status = 'submitted'
    app.vault.db.outbox.pin((admit.said,), record)
    page._response_dialog.close()
    page._on_row_action(row, 'View')
    qapp.processEvents()
    assert page.messages.count() == 0
    assert not page.retry_button.isVisible()
    assert 'acknowledgment submitted' in page.summary.text()
    assert len(page._rows) == 2  # Both local roles, one exchange.
    assert not page.tables[1]._static_data
    row, = page.history_tables[1]._static_data
    assert row['Status'] == 'Admit'
    page.view_credential_button.click()
    detail = page._credential_dialog
    assert detail.credential_said == acdc.said and detail.received
    if rules:
        assert any(label.text() == rules['l'] and label.isVisibleTo(detail)
                   for label in detail.findChildren(QLabel))
    detail.history_button.click()
    assert page._credential_filter == acdc.said
    assert not page.history_tables[page.stack.currentIndex()].isHidden()
    assert page.history_tables[page.stack.currentIndex()]._static_data[0]['root'] == offer.said
    # An outgoing presentation links to the holder's Received inventory.
    verifier = app.hby.makeHab(name='verifier')
    received = ReceivedCredentialsListPage(parent)
    received._on_row_action({'SAID': acdc.said}, 'Offer')
    composer = parent._credential_exchange_dialog
    composer.recipient.setCurrentIndex(composer.recipient.combo_box.findData(verifier.pre))
    composer.send_button.click()
    presented_offer, = [exn for _, exn in app.hby.db.exns.getTopItemIter()
                       if exn.route == '/ipex/offer' and exn.said != offer.said]
    assert presented_offer.pre == holder.pre
    assert presented_offer.sad['ri'] == verifier.pre
    assert not exchanging.loadParsedNestedSubstreams(app.hby, presented_offer.said)
    assert presented_offer.sad['a']['o'] == [acdc.said]
    assert app.vault.db.issued.get((acdc.said,)) is not None
    assert app.vault.db.accepted.get((acdc.said,)) is not None
    presentation, atc = ipexing.grant(app.vault, holder, acdc.said, verifier.pre)
    ipexing.prepare(app.vault, holder, presentation, atc)
    _wait_for(lambda: any(row['root'] == presentation.said for row in page.tables[0]._static_data))
    row = next(row for row in page.tables[0]._static_data if row['root'] == presentation.said)
    page._on_row_action(row, 'View')
    page.view_credential_button.click()
    assert page._credential_dialog.received
    assert page._credential_dialog.credential_said == acdc.said


@pytest.mark.parametrize('multiple_senders', [False, True])
def test_received_offer_keeps_local_sender_for_external_issuee(ipex_vaults, multiple_senders):
    from locksmith.ui.vault.credentials.start import StartExchangeDialog
    from test_credentialing import _issue, _load_schema
    from test_ipex_policy import _introduce
    from test_keri_v2_compat import _deliver_ipex

    source, receiver = ipex_vaults('offer-source'), ipex_vaults('offer-receiver')
    issuer, subject = source.hby.makeHab(name='issuer'), source.hby.makeHab(name='subject')
    reviewer = receiver.hby.makeHab(name='reviewer')
    sender = receiver.hby.makeHab(name='proxy') if multiple_senders else reviewer
    schema = _load_schema(source, issuer)
    receiver.hby.db.schema.pin((schema.said,), schema)
    _introduce(source, receiver)
    _introduce(receiver, source)
    saids = [_issue(source, schema, subject, authentication='signature') for _ in range(2)]
    for said in saids:
        grant, atc = ipexing.grant(source.vault, issuer, said, reviewer.pre)
        _deliver_ipex(receiver.vault, ipexing.prepare(source.vault, issuer, grant, atc))
        ipexing.admit(receiver.vault, reviewer, grant.said)
    receiver.vault.org.replace(issuer.pre, {'alias': 'issuer'})
    parent = QWidget()
    parent.app = receiver
    composer = StartExchangeDialog(receiver, parent, 'Offer', received=True)
    assert composer.selection.count() == 2
    assert composer.sender.isHidden() is (not multiple_senders)
    if multiple_senders:
        composer.sender.setCurrentIndex(composer.sender.combo_box.findData(sender.pre))
    assert composer.sender.currentData() == sender.pre
    composer.recipient.setCurrentIndex(composer.recipient.combo_box.findData(issuer.pre))
    for said in reversed(saids):
        composer.selection.setCurrentIndex(composer.selection.combo_box.findData(said))
        assert composer.sender.currentData() == sender.pre
        assert composer.send_button.isEnabled()


def test_notifications_do_not_replay_history_and_exchange_read_keeps_decision(wallet):
    from locksmith.core.vaulting import NotificationToastDoer

    app = wallet('toast-ui')
    notifier = app.vault.notifier
    notifier.add({'r': '/test', 'message': 'Older'})
    notifier.add({'r': '/test', 'message': 'Newer'})
    doer = NotificationToastDoer(app.vault)
    doer._remember_notifications()
    events = []
    app.vault.signals.doer_event.connect(lambda name, event, data: events.append((name, event, data)))
    notes = list(notifier.noter.notes.getTopItemIter())
    notifier.mar(notes[-1][0][1])
    doer.recur(0)
    assert events == []
    notifier.add({'r': '/test', 'message': 'New arrival'})
    doer.recur(1)
    assert len(events) == 1
    assert events[0][2]['message'] == 'New arrival'
    assert events[0][2]['pending_count'] == 2
    doer.recur(2)
    assert len(events) == 1
    issuer, holder = app.hby.makeHab(name='issuer'), app.hby.makeHab(name='holder')
    acdc, _, _ = issue(app, issuer, holder.pre, authentication='anchor')
    request = ipexing.start(app.vault, holder, issuer.pre, 'Apply', schema=acdc.schema)
    offer = ipexing.respond(app.vault, request, 'Offer', credential_said=acdc.said)
    agree = ipexing.respond(app.vault, offer, 'Agree')
    for stage, said, sender, ilk in [('Apply', request, 'holder', 'xip'),
                                     ('Offer', offer, 'issuer', 'exn'),
                                     ('Agree', agree, 'holder', 'exn')]:
        notifier.add({'r': f'/{ilk}/ipex/{stage.lower()}', 'd': said})
        doer.recur(3)
        assert events[-1][2]['message'] == f'{stage} from {sender}: Native Credential'
    grant, atc = ipexing.grant(app.vault, issuer, acdc.said, holder.pre)
    ipexing.prepare(app.vault, issuer, grant, atc)
    notifier.add({'r': '/xip/ipex/grant', 'd': grant.said})
    doer.recur(4)
    assert events[-1][2]['message'] == 'Grant from issuer: Native Credential'
    parent = QWidget()
    parent.app = app
    page = CredentialActivityPage(parent)
    page.set_vault_name('toast-ui')
    _wait_for(lambda: page.tables[1].total_items)
    row = next(row for row in page.tables[1]._static_data if row['root'] == grant.said)
    page._on_row_action(row, 'View')
    assert all(note.read for _, note in list(notifier.noter.notes.getTopItemIter())
               if note.attrs.get('d') == grant.said)
    assert row['_attention']
    assert events[-1][:2] == ('MailboxListener', 'mark_as_read')


def test_request_creates_registry_without_manual_input_and_cancel_resumes(ipex_vaults, qapp, monkeypatch, request):
    from copy import deepcopy
    from keri.core import eventing, scheming
    from locksmith.core import credentialing, registries
    from locksmith.ui.vault.credentials.start import StartExchangeDialog
    from test_credentialing import _load_schema

    from locksmith.ui.styles import set_global_styles
    previous_style = qapp.styleSheet()
    set_global_styles(qapp)
    request.addfinalizer(lambda: qapp.setStyleSheet(previous_style))
    app = ipex_vaults('automatic-request-ui')
    holder = app.hby.makeHab(name='holder')
    issuer = app.hby.makeHab(name='issuer')
    schema = _load_schema(app, issuer)
    definition = deepcopy(schema.sed)
    block = credentialing.attribute_schemas(definition)[0]
    block.setdefault('properties', {}).update(i={'type': 'string'}, rd={'type': 'string', 'minLength': 44})
    block['required'] = ['i', 'rd']
    aggregate_schema = deepcopy(definition)
    aggregate_schema['properties'].pop('a')
    aggregate_schema['properties']['A'] = {'type': 'array', 'items': {'anyOf': [{'type': 'string'}, block]}}
    # The locked protocol only enforces presentation registries in a.i/a.rd.
    assert not ipexing.requests_presentation_registry(aggregate_schema)
    schema = scheming.Schemer(sed=definition)
    app.hby.db.schema.pin((schema.said,), schema)
    app.vault.db.issuers.pin((schema.said,), issuer.pre)
    app.vault.remove([app.vault.ipex_outbox])
    parent = QWidget()
    submitted = []

    # Requesting an existing credential must not create the requester's registry,
    # even when its schema declares an issuee registry for original issuance.
    before = holder.kever.sn
    presentation = StartExchangeDialog(app, parent, 'Apply', schema=schema.said, intent='presentation')
    presentation.sender.setCurrentIndex(presentation.sender.combo_box.findData(holder.pre))
    presentation.recipient.setCurrentIndex(presentation.recipient.combo_box.findData(issuer.pre))
    requested = []
    presentation.submitted.connect(requested.append)
    presentation.open()
    assert presentation.registry_notice.isHidden() and presentation._auth_panel is None
    presentation.send_button.click()
    assert len(requested) == 1
    assert 'preg' not in app.hby.db.exns.get((requested[0],)).sad['a']
    assert holder.kever.sn == before and not app.rgy.regs
    assert not list(app.vault.db.requests.getTopItemIter())
    app.vault.db.outbox.rem((requested[0],))
    presentation.close()

    witness = app.hby.makeHab(name='witness', transferable=False)
    holder.rotate(adds=[witness.pre], toad=1)
    receipts = parsing.Parser(kvy=eventing.Kevery(db=app.hby.db, lax=True, local=False),
                              version=kering.Vrsn_2_0)
    receipts.parse(ims=bytearray(witness.witness(
        holder.kever.serder, version=kering.Vrsn_2_0, gvrsn=kering.Vrsn_2_0)))
    monkeypatch.setattr(app.plugin_manager, 'get_witness_batches',
                        lambda vault, pre: SimpleNamespace(batches=[[witness.pre]]))

    def open_request():
        dialog = StartExchangeDialog(app, parent, 'Apply')
        dialog.sender.setCurrentIndex(dialog.sender.combo_box.findData(holder.pre))
        dialog.recipient.setCurrentIndex(dialog.recipient.combo_box.findData(issuer.pre))
        dialog.submitted.connect(submitted.append)
        dialog.open()
        dialog.selection.setCurrentIndex(dialog.selection.combo_box.findData(schema.said))
        return dialog

    fail_publication = [False]
    receipt_calls = []

    def pending_receipt(self, pre, sn=None, auths=None):
        receipt_calls.append(sn)
        if len(receipt_calls) == 1:
            return  # The witness returned without a receipt.
        while not app.hby.db.fullyWitnessed(holder.kever.serder):
            yield self.tock

    def stalled_publication(self, registries):
        while not fail_publication[0]:
            yield self.tock
        raise TimeoutError('Registry service refused the request (HTTP 404)')

    with monkeypatch.context() as patch:
        patch.setattr(registries.CreateRegistryDoer, 'publish', stalled_publication)
        patch.setattr(registries.LocksmithReceiptor, 'receipt', pending_receipt)
        dialog = open_request()
        assert not dialog.preview.findChildren(QCheckBox)
        assert dialog.registry_notice.isVisible()
        assert 'Sending this request creates and publishes' in dialog.registry_notice.text()
        assert 'controlled by holder' in dialog.registry_notice.text()
        assert not app.rgy.regs and not list(app.vault.db.requests.getTopItemIter())
        assert dialog.auth_notice.isVisible()
        qapp.processEvents()
        assert dialog.scroll_area.verticalScrollBar().maximum() == 0
        dialog.send_button.click()
        qapp.processEvents()
        assert 'passcode' in dialog.error_label.text()
        assert dialog.scroll_area.verticalScrollBar().maximum() == 0
        assert dialog._request_doer is None
        for field in dialog._auth_panel.passcode_fields.values():
            field.setText('123456')
        dialog.send_button.click()
        operation = dialog._request_doer.request_id
        for _ in range(32):
            app.qtask.run()
        _wait_for(lambda: dialog.error_banner.height() > 0)
        assert 'Missing witness receipts (0 of 1 required)' in dialog.error_label.text()
        assert 'not been sent' in dialog.error_label.text()
        assert dialog.progress.isHidden() and dialog._auth_panel.isVisible()
        assert not submitted
        for field in dialog._auth_panel.passcode_fields.values():
            field.setText('123456')
        dialog.send_button.click()
        assert dialog._request_doer.request_id == operation
        for _ in range(32):
            app.qtask.run()
        assert 'Waiting for the witness' in dialog.progress.text()
        _wait_for(lambda: dialog.error_banner.maximumHeight() == 0)
        assert not submitted
        receipts.parse(ims=bytearray(witness.witness(
            holder.kever.serder, version=kering.Vrsn_2_0, gvrsn=kering.Vrsn_2_0)))
        for _ in range(32):
            app.qtask.run()
        assert 'Publishing and verifying' in dialog.progress.text()
        assert dialog._auth_panel.isHidden() and dialog.auth_notice.isHidden()
        registry = app.rgy.registryByName('request-' + operation).regk
        sequence = holder.kever.sn
        fail_publication[0] = True
        for _ in range(32):
            app.qtask.run()
        assert dialog._request_doer.done
        assert dialog.progress.isHidden() and dialog._auth_panel.isHidden()
        assert 'Registry created.' in dialog.error_label.text() and 'HTTP 404' in dialog.error_label.text()
        assert dialog.send_button.text() == 'Retry request' and dialog.send_button.isEnabled()
        assert dialog.scroll_area.verticalScrollBar().maximum() == 0
        fail_publication[0] = False
        dialog.send_button.click()
        for _ in range(32):
            app.qtask.run()
        assert dialog._request_doer.request_id == operation
        assert holder.kever.sn == sequence and receipt_calls == [sequence, sequence]
        _wait_for(lambda: dialog.error_banner.maximumHeight() == 0)
        dialog.close()
        for _ in range(32):
            app.qtask.run()
        assert not submitted and not list(app.vault.db.outbox.getTopItemIter())
        assert dialog._request_doer not in app.vault.doers
    dialog = open_request()
    assert dialog._auth_panel is None and dialog.auth_notice.isHidden()
    assert 'already created' in dialog.progress.text()
    dialog.send_button.click()
    assert dialog._request_doer.request_id == operation
    for _ in range(128):
        app.qtask.run()
        qapp.processEvents()
        if submitted:
            break
    assert len(submitted) == 1 and not dialog.isVisible()
    assert len(app.rgy.regs) == 1
    assert holder.kever.sn == sequence
    request = app.hby.db.exns.get((submitted[0],))
    assert request.sad['a']['preg'] == registry
    assert request.sad['q']['dp'] == [[[schema.said, '/', []]]]
    issue = IssueCredentialDialog(app, parent, request_said=request.said)
    assert 'rd' not in issue._dynamic_field_widgets
    attributes = issue._extract_credential_attributes()
    assert attributes['rd'] == registry
    assert issue._validate_fields()
    created, events = [], []
    app.vault.signals.doer_event.connect(lambda *event: events.append(event))
    issue.credential_created.connect(created.append)
    verified = [False]
    monkeypatch.setattr(app.vault, 'registry_evidence', SimpleNamespace(
        observer_url='http://observer.example', ensure=lambda regk, hab: regk != registry or verified[0],
        published=lambda regk: True, errors={}))
    registry_count = len(app.rgy.regs)
    issue._on_issue()
    for _ in range(16):
        app.qtask.run()
    assert issue.issue_button.text() == 'Checking presentation registry…'
    assert not created and not issue.issue_button.isEnabled()
    assert len(app.rgy.regs) == registry_count
    verified[0] = True
    for _ in range(128):
        app.qtask.run()
        if created:
            break
    assert len(created) == 1, events
    credential = credentialing.credential(app.vault, created[0])['sad']
    assert credential['a']['rd'] == registry
    issue.close()
    parent.close()


def test_delivery_repair_returns_to_saved_request_and_closes_with_it(wallet, qapp):
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QPushButton
    from locksmith.ui.toolkit.widgets import LocksmithDialog
    from locksmith.ui.vault.credentials.start import StartExchangeDialog

    app = wallet('repair-dialog-stack')
    sender, recipient = [app.hby.makeHab(name=name) for name in ('sender', 'recipient')]
    schemer = schema()
    app.hby.db.schema.pin((schemer.said,), schemer)
    parent = QWidget()
    parent.show()
    request = StartExchangeDialog(app, parent, 'Apply', schema=schemer.said, intent='presentation')
    request.sender.setCurrentIndex(request.sender.combo_box.findData(sender.pre))
    request.recipient.setCurrentIndex(request.recipient.combo_box.findData(recipient.pre))
    request.open()
    for action in ('cancel', 'close', 'escape', 'accept'):
        request._repair_route()
        repair = request._repair_dialog
        repair.alias_field.setText('Saved contact')
        qapp.processEvents()
        assert repair.isVisible() and not request.isVisible()
        assert repair.windowHandle().transientParent().isVisible()
        assert repair.windowType() == Qt.WindowType.Dialog
        assert repair.windowOpacity() == 1.0
        if action == 'cancel':
            repair.cancel_button.click()
        elif action == 'close':
            next(button for button in repair.findChildren(QPushButton)
                 if button.accessibleName() == 'Close dialog').click()
        elif action == 'escape':
            QTest.keyClick(repair, Qt.Key.Key_Escape)
        else:
            repair.accept()
        qapp.processEvents()
        assert request.isVisible() and not repair.isVisible()
        assert request.sender.currentData() == sender.pre
        assert request.recipient.currentData() == recipient.pre
        assert request.selection.currentData() == schemer.said
        assert [widget for widget in qapp.topLevelWidgets()
                if isinstance(widget, LocksmithDialog) and widget.isVisible()] == [request]
    request._repair_route()
    assert request._repair_dialog.alias_field.text() == 'Saved contact'
    request.reject()
    qapp.processEvents()
    assert not request.isVisible() and not request._repair_dialog.isVisible()
    assert not list(app.vault.db.outbox.getTopItemIter())
    parent.close()


def test_identifier_connection_details_and_cancelled_setup(ipex_vaults, monkeypatch, qapp, tmp_path):
    import asyncio
    from locksmith.db.basing import ConnectionRecord
    from locksmith.ui.vault.identifiers.view import ViewIdentifierDialog
    from locksmith.ui.vault.shared import messaging, export

    app = ipex_vaults('messaging-details')
    hab = app.hby.makeHab(name='recipient')
    dialog = ViewIdentifierDialog('', app, hab.name)
    assert not dialog.connection_section.content_area.isVisible()
    connections = app.vault.db.connections
    connections.pin((hab.pre, 'former-mailbox'), ConnectionRecord(error='obsolete', paused=True))
    connections.pin((hab.pre, hab.pre), ConnectionRecord(error='offline', attempts=5))
    dialog._refresh_receiving()
    assert dialog.receiving_status.text() == 'Reconnecting to mailbox'
    assert f'{hab.pre}\noffline' in dialog.connection_details.text()
    assert 'obsolete' not in dialog.connection_details.text()
    connections.pin((hab.pre, hab.pre), ConnectionRecord(error='denied', paused=True))
    dialog._refresh_receiving()
    assert dialog.receiving_status.text() == 'Messaging needs attention'
    assert 'Polling paused' in dialog.connection_details.text()
    dialog._copy_contact_link()
    assert f'/oobi/{hab.pre}/mailbox/{hab.pre}' in qapp.clipboard().text()
    resumed = []
    errors = []
    async def pending(*args):
        await asyncio.Future()
    monkeypatch.setattr(messaging, 'receiving_ready', lambda *args: False)
    monkeypatch.setattr(messaging, 'ensure_receiving', pending)
    path = tmp_path / 'recipient.cesr'
    monkeypatch.setattr(export.QFileDialog, 'getSaveFileName', lambda *args: (str(path), ''))
    async def cancel():
        dialog.open()
        assert messaging.prepare_messaging(dialog, app, hab, lambda: resumed.append(True), errors.append)
        task = dialog._messaging_task
        await asyncio.sleep(0)
        assert not dialog.content_layout.parentWidget().isEnabled()
        assert dialog.close_button.isEnabled()
        dialog.reject()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert resumed == [] and errors == []
    asyncio.run(cancel())
    dialog.open()
    dialog.share_button.click()
    assert path.read_bytes().startswith(hab.iserder.raw)
    dialog.reject()
