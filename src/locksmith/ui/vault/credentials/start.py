"""Start a credential exchange from its schema or inventory."""
from PySide6.QtCore import Qt, Signal, QSignalBlocker
from PySide6.QtWidgets import QWidget, QVBoxLayout, QHBoxLayout, QLabel
from keri.core import SerderACDC

from locksmith.core import credentialing, ipexing, sedi
from locksmith.ui.vault.shared.messaging import prepare_messaging
from locksmith.core.habbing import list_eligible_local_identifiers
from locksmith.ui.toolkit.widgets import LocksmithButton, LocksmithDialog, LocksmithInvertedButton
from locksmith.ui.toolkit.widgets.fields import FloatingLabelComboBox
from locksmith.ui.vault.credentials.disclosure import DisclosureFields, DisclosureSelection, RegistryCheckWait
from locksmith.ui.vault.credentials.presentation import (
    attribute_label, copy_usage, credential_details, credential_name, identifier_name,
)
from locksmith.ui.vault.remotes.add import AddRemoteIdentifierDialog
from locksmith.ui.vault.shared.witness_auth_mixin import WitnessAuthenticationPanel


class RequestDisclosure(QWidget):
    """Request attributes from a credential and its declared source links."""

    changed = Signal()

    def __init__(self, schema, schemas, parent=None):
        super().__init__(parent)
        self.schemas = schemas
        self.default_sources = sedi.BESPOKE_SOURCES if schema.get('$id') == sedi.BESPOKE else {}
        self.links = {}
        edges = credentialing.schema_detail(schema.get('properties', {}).get('e')) or {}
        self.slots = {name: detail for name, definition in edges.get('properties', {}).items()
                      if (detail := credentialing.schema_detail(definition))
                      and 'n' in detail.get('properties', {})}
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        self.fields = DisclosureFields(schema)
        self.fields.changed.connect(self.changed)
        layout.addWidget(self.fields)
        self.link_rows = QVBoxLayout()
        layout.addLayout(self.link_rows)
        self.add_information = FloatingLabelComboBox('Add information from a linked credential')
        layout.addWidget(self.add_information)
        self._available_links()
        self.add_information.currentIndexChanged.connect(self._add_link)

    def _available_links(self):
        with QSignalBlocker(self.add_information):
            self.add_information.clear()
            self.add_information.addItem('Choose information', None)
            for name, definition in self.slots.items():
                if name not in self.links:
                    label = attribute_label(name, definition)
                    self.add_information.addItem(label, name)
        self.add_information.setVisible(len(self.links) < len(self.slots))

    def _add_link(self, *_):
        name = self.add_information.currentData()
        if name is None:
            return
        definition = self.slots[name]
        row = QWidget()
        layout = QVBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        heading = QHBoxLayout()
        selector = FloatingLabelComboBox(attribute_label(name, definition))
        selector.addItem('Choose credential type', None)
        fixed = definition.get('properties', {}).get('s', {}).get('const')
        for said, schemer in self.schemas.items():
            if fixed is None or said == fixed:
                selector.addItem(credential_name(schemer.sed), said)
        remove = LocksmithInvertedButton('Remove')
        remove.setAccessibleName('Remove ' + name)
        heading.addWidget(selector, 1)
        heading.addWidget(remove)
        layout.addLayout(heading)
        self.links[name] = {'row': row, 'selector': selector, 'fields': {}, 'fixed': fixed}
        self.link_rows.addWidget(row)
        selector.currentIndexChanged.connect(lambda *_: self._select_link(name))
        remove.clicked.connect(lambda: self._remove_link(name))
        if fixed and selector.count() == 2:
            selector.setCurrentIndex(1)
            selector.setEnabled(False)
        elif fixed is None and (default := self.default_sources.get(name)) in self.schemas:
            selector.setCurrentIndex(selector.combo_box.findData(default))
        self._available_links()
        self.changed.emit()

    def _select_link(self, name):
        link = self.links[name]
        said = link['selector'].currentData()
        for fields in link['fields'].values():
            fields.hide()
        if said:
            if said not in link['fields']:
                fields = DisclosureFields(self.schemas[said].sed)
                fields.changed.connect(self.changed)
                link['fields'][said] = fields
                link['row'].layout().addWidget(fields)
            link['fields'][said].show()
        self.changed.emit()

    def _remove_link(self, name):
        row = self.links.pop(name)['row']
        self.link_rows.removeWidget(row)
        row.deleteLater()
        self._available_links()
        self.changed.emit()

    @staticmethod
    def _requested_fields(widget):
        selected = widget.selected_fields()
        if selected:
            selected.extend(field['path'] for field in widget.descriptions if field['required'])
        return selected

    def disclosure_plan(self, said):
        graph = [[said, '/', self._requested_fields(self.fields)]]
        for name in self.slots:
            if name not in self.links:
                continue
            link = self.links[name]
            source = link['selector'].currentData()
            if not source:
                if link['fixed'] and link['fixed'] not in self.schemas:
                    raise ValueError('Load the linked credential schema before requesting this information.')
                raise ValueError('Choose a credential type for the linked information.')
            graph.append([source, f'/e/{name}/_/', self._requested_fields(link['fields'][source])])
        return [graph]


class StartExchangeDialog(LocksmithDialog):
    """Start a credential request or offer with a compact preview."""

    submitted = Signal(str)

    def __init__(self, app, parent, action, *, schema=None, credential_said=None, received=False,
                 intent='issuance'):
        self.app, self.vault, self.action = app, app.vault, action
        self.received = received
        self.intent = intent
        self._offer_error = ''
        self._requests = {}
        self._offers = {}
        self._issuance_offers = {}
        self._issuer_delivery = False
        self._request_doer = None
        self._repair_dialog = None
        self._request_submitted = False
        self._closed = False
        self._auth_panel = None
        self._auth_controller = None
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(0, 12, 0, 0)
        layout.setSpacing(16)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        if action == 'Apply':
            explanation = QLabel(
                'Ask an issuer for a new credential.' if intent == 'issuance' else
                'Ask a holder to share information from a credential they already have.')
            explanation.setWordWrap(True)
            layout.addWidget(explanation)
        if action == 'Offer':
            self.offer_explanation = QLabel()
            self.offer_explanation.setWordWrap(True)
            layout.addWidget(self.offer_explanation)
        views = credentialing.credentials(self.vault, received=True if received else None) if action == 'Offer' else []
        self._copies = {}
        self._original = None
        self._chosen_copy = None
        if received and credential_said:
            for primary, copies in sedi.copy_groups(self.vault, views).items():
                if credential_said == primary or any(c.said == credential_said for c in copies):
                    self._original = primary
                    self._copies = {c.said: c for c in copies if c.active}
                    if credential_said != primary:
                        self._chosen_copy = credential_said
                    break
        self.sender = FloatingLabelComboBox('Your identifier')
        for identifier in list_eligible_local_identifiers(app):
            self.sender.addItem(self._name(identifier['prefix']), identifier['prefix'])
        if self.sender.count() != 1 and not self._original:
            self.sender.setCurrentIndex(-1)
            layout.addWidget(self.sender)
        else:
            self.sender.hide()
        self.recipient = FloatingLabelComboBox('To')
        layout.addWidget(self.recipient)
        label = 'Credential type' if action == 'Apply' else 'Credential'
        self.selection = FloatingLabelComboBox('Identity' if self._original else label)
        if action == 'Apply':
            self.schemas = credentialing.request_schemas(self.vault)
            self.selection.addItem('Choose credential type', None)
            for said, schemer in self.schemas.items():
                self.selection.addItem(credential_name(schemer.sed), said)
        elif self._original:
            self.selection.combo_box.setPlaceholderText('Choose an identity')
            for copy in self._copies.values():
                self.selection.addItem(f'Copy {copy.number} · {copy_usage(self.vault, copy)}', copy.said)
                self.sender.addItem(self._name(copy.aid), copy.aid)
            if any(v['sad']['d'] == self._original and v['status']['et'] == 'issued' for v in views):
                self.selection.addItem('Original identifier', self._original)
            self.selection.setCurrentIndex(-1)
        else:
            for view in views:
                if view['status']['et'] in ('issued', 'authenticated'):
                    self.selection.addItem(credential_name(view['schema']) + ' · ' + view['sad']['d'][:8] + '…',
                                           view['sad']['d'])
        selected = schema if action == 'Apply' else credential_said
        if selected and not self._original:
            self.selection.setCurrentIndex(self.selection.combo_box.findData(selected))
            self.selection.setEnabled(False)
        layout.addWidget(self.selection)
        self.preview = QWidget()
        preview_layout = QVBoxLayout(self.preview)
        preview_layout.setContentsMargins(0, 0, 0, 0)
        self.preview.setVisible(action != 'Apply' or intent == 'presentation')
        layout.addWidget(self.preview)
        self.registry_notice = QLabel()
        self.registry_notice.setTextFormat(Qt.TextFormat.PlainText)
        self.registry_notice.setWordWrap(True)
        self.registry_notice.hide()
        layout.addWidget(self.registry_notice)
        self.auth_notice = QLabel('Enter the witness code to approve registry setup. '
                                 'Locksmith then publishes the registry and sends your request automatically.')
        self.auth_notice.setWordWrap(True)
        self.auth_notice.hide()
        layout.addWidget(self.auth_notice)
        self.authentication = QVBoxLayout()
        layout.addLayout(self.authentication)
        self.progress = QLabel()
        self.progress.setWordWrap(True)
        self.progress.hide()
        layout.addWidget(self.progress)
        self.error = QLabel()
        self.error.setTextFormat(Qt.TextFormat.PlainText)
        self.error.setWordWrap(True)
        self.error.hide()
        layout.addWidget(self.error)
        self.repair_button = LocksmithInvertedButton('Import delivery details')
        self.repair_button.clicked.connect(self._repair_route)
        layout.addWidget(self.repair_button)
        cancel = LocksmithInvertedButton('Cancel')
        self.send_button = LocksmithButton('Send request' if action == 'Apply' else 'Send offer')
        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        buttons.addStretch()
        buttons.addWidget(cancel)
        buttons.addWidget(self.send_button)
        title = 'Share SEDI Core' if self._original else 'Offer credential'
        if action == 'Apply':
            title = 'Request presentation' if intent == 'presentation' else 'Request credential'
        super().__init__(parent, title=title,
                         content=content, buttons=buttons, show_title_divider=False)
        self.error_label.setTextFormat(Qt.TextFormat.PlainText)
        self.fit_content(640 if action == 'Apply' and intent == 'issuance' else 540)
        self.registry_wait = RegistryCheckWait(self, content, self._send, self._messaging_error)
        cancel.clicked.connect(self.close)
        self.send_button.clicked.connect(self._send)
        self.sender.currentIndexChanged.connect(self._update_recipients)
        self.recipient.currentIndexChanged.connect(self._recipient_changed)
        self.selection.currentIndexChanged.connect(self._select_sender)
        self.vault.signals.doer_event.connect(self._request_event)
        self.finished.connect(self._finished)
        self._select_sender()
        self._update_recipients()

    def showEvent(self, event):
        super().showEvent(event)
        # Hidden schema choices acquire their final layout metrics when shown.
        self.fit_content(self.width())

    def _name(self, pre):
        return identifier_name(self.vault, pre)

    def _update_recipients(self, *_):
        """Keep the recipient choice when it remains valid for the sender."""
        if self.app.vault is not self.vault or getattr(self.vault, 'closed', False):
            self.send_button.setEnabled(False)
            return
        selected = self.recipient.currentData()
        peers = {contact['id'] for contact in self.vault.org.list()}
        peers.update(self.vault.hby.prefixes)
        peers.difference_update(sedi.copy_aids(self.vault))
        peers.discard(self.sender.currentData())
        with QSignalBlocker(self.recipient):
            self.recipient.clear()
            self.recipient.addItem('Choose a contact', None)
            for pre in sorted(peers, key=lambda pre: (self._name(pre).casefold(), pre)):
                self.recipient.addItem(self._name(pre), pre)
            self.recipient.setCurrentIndex(max(0, self.recipient.combo_box.findData(selected)))
        if self.action == 'Offer':
            self._recipient_changed()
        else:
            self._check_route()

    def _recipient_changed(self, *_):
        if self._original:
            # Choices for one contact must not carry over to a different contact.
            for offer in self._offers.values():
                offer.hide()
                offer.deleteLater()
            self._offers.clear()
            peer = self.recipient.currentData()
            previous = next((c.said for c in self._copies.values() if peer in c.recipients), None)
            unused = next((c.said for c in self._copies.values() if not c.recipients), None)
            choice = self._chosen_copy or previous or (unused if peer else None)
            with QSignalBlocker(self.selection):
                self.selection.setCurrentIndex(self.selection.combo_box.findData(choice) if choice else -1)
        self._select_sender()

    def _select_sender(self, *_):
        if self._closed or self.app.vault is not self.vault or getattr(self.vault, 'closed', False):
            self.send_button.setEnabled(False)
            return
        if self.action == 'Apply' and self.intent == 'presentation':
            for request in self._requests.values():
                request.hide()
            said = self.selection.currentData()
            self._offer_error = ''
            try:
                if said:
                    if said not in self._requests:
                        request = RequestDisclosure(self.schemas[said].sed, self.schemas)
                        request.changed.connect(self._check_route)
                        self._requests[said] = request
                        self.preview.layout().addWidget(request)
                    self._requests[said].show()
            except ValueError as error:
                self._offer_error = str(error)
        if self._original:
            said = self.selection.currentData()
            pre = credentialing.credential(self.vault, said, received=True)['subject'] if said else None
            with QSignalBlocker(self.sender):
                self.sender.setCurrentIndex(self.sender.combo_box.findData(pre) if pre else -1)
        elif self.action == 'Offer' and self.selection.currentData() and self.sender.currentData() is None:
            said = self.selection.currentData()
            view = credentialing.credential(self.vault, said, received=self.received)
            pre = (view['sad']['i'] if not self.received and self.vault.db.issued.get((said,))
                   else view['subject'])
            index = self.sender.combo_box.findData(pre)
            if index >= 0:
                self.sender.setCurrentIndex(index)
        if self.action == 'Offer':
            for offer in self._offers.values():
                offer.hide()
            for offer in self._issuance_offers.values():
                offer.hide()
            self._offer_error = ''
            self._issuer_delivery = False
            self.offer_explanation.setVisible(not self._original)
            if self._original and self.recipient.currentData() and not self.selection.currentData():
                self.offer_explanation.setText('No unused copies. Choose an identity or request more copies.')
                self.offer_explanation.show()
            try:
                said = self.selection.currentData()
                if said:
                    view = credentialing.credential(self.vault, said, received=self.received)
                    self._issuer_delivery = ipexing.issuer_delivery(
                        self.sender.currentData(), self.recipient.currentData(), SerderACDC(sad=view['sad']))
                    if self._issuer_delivery:
                        self.offer_explanation.setText(
                            'The complete credential and its supporting authority chain are included in this offer '
                            'so the recipient can review every value before agreeing.')
                        if said not in self._issuance_offers:
                            offer = QWidget()
                            offer_layout = QVBoxLayout(offer)
                            offer_layout.setContentsMargins(0, 0, 0, 0)
                            _, _, plan, nodes = ipexing._credential_evidence(self.vault, said)
                            for _, prefix, _ in plan[0]:
                                offer_layout.addWidget(credential_details(
                                    self.vault, ipexing.disclosure_node(nodes, said, prefix)))
                            self._issuance_offers[said] = offer
                            self.preview.layout().addWidget(offer)
                        self._issuance_offers[said].show()
                    else:
                        if self._original:
                            copy = self._copies.get(said)
                            if not copy:
                                self.offer_explanation.setText('This shares your original identifier.')
                                self.offer_explanation.show()
                            elif copy.recipients and self.recipient.currentData() not in copy.recipients:
                                self.offer_explanation.setText('Reusing this identifier can link you across contacts.')
                                self.offer_explanation.show()
                        else:
                            self.offer_explanation.setText(
                                'Choose what you are willing to share. Optional fields start unselected. '
                                'The presentation offer names your choices; values are shared after agreement.')
                        if said not in self._offers:
                            offer = DisclosureSelection(self.vault, said, compact=bool(self._original))
                            offer.changed.connect(self._check_route)
                            self._offers[said] = offer
                            self.preview.layout().addWidget(offer)
                        self._offers[said].show()
            except Exception as error:
                self._offer_error = str(error)
        self._check_route()

    def _check_route(self, *_):
        if self._request_doer is not None and not self._request_doer.done:
            return
        if self.app.vault is not self.vault or getattr(self.vault, 'closed', False):
            self.send_button.setEnabled(False)
            return
        if self._request_doer is None and self.error_label.text():
            self.clear_error(resize_dialog=False)
            self.error_label.clear()
        hab = self.vault.hby.habByPre(self.sender.currentData())
        needs_registry = self._needs_registry()
        if needs_registry:
            controller_name = self._name(hab.pre) if hab else 'your selected identifier'
            self.registry_notice.setText(
                'Sending this request creates and publishes a presentation registry '
                f'controlled by {controller_name}. Setup finishes before Locksmith contacts the issuer. '
                'The issuer includes this registry in your new credential. '
                'Retrying an unfinished request reuses its registry.')
        authenticated = needs_registry and self._request_authenticated()
        self.registry_notice.setVisible(needs_registry and not authenticated)
        if self.action == 'Apply' and self._request_doer is None:
            self.progress.setText('Registry already created. Sending resumes setup and sends your request.'
                                  if authenticated else '')
            self.progress.setVisible(bool(authenticated))
        controller = hab.pre if hab and needs_registry and hab.kever.wits and not authenticated else None
        self.auth_notice.setVisible(bool(controller))
        if controller != self._auth_controller:
            if self._auth_panel is not None:
                self.authentication.removeWidget(self._auth_panel)
                self._auth_panel.deleteLater()
                self._auth_panel = None
            self._auth_controller = controller
            if controller:
                self._auth_panel = WitnessAuthenticationPanel(self.app, hab, list(hab.kever.wits), self)
                self.authentication.addWidget(self._auth_panel)
                self._auth_panel.show()
        recipient = self.recipient.currentData()
        error = self._offer_error
        if self.action == 'Apply' and not error and self.selection.currentData() in self._requests:
            try:
                self._requests[self.selection.currentData()].disclosure_plan(self.selection.currentData())
            except ValueError as ex:
                error = str(ex)
        missing_recipient = False
        if hab is not None and recipient and recipient != hab.pre and not error:
            try:
                ipexing._require_route(self.vault, hab, recipient)
            except ipexing.MissingRouteError as ex:
                error = str(ex)
                missing_recipient = True
            except Exception as ex:
                error = str(ex)
        self.error.setText(error)
        self.error.setVisible(bool(error))
        self.repair_button.setVisible(missing_recipient)
        self.send_button.setEnabled(bool(hab and recipient and recipient != hab.pre
                                         and self.selection.currentData() and not error))
        self.fit_content(self.width())

    def _repair_route(self):
        if self._closed or self.app.vault is not self.vault:
            return
        if self._repair_dialog is None:
            self._repair_dialog = AddRemoteIdentifierDialog(self.app, self.parentWidget())
            self._repair_dialog.finished.connect(self._return_from_repair)
        self.hide()
        self._repair_dialog.open()

    def _return_from_repair(self, *_):
        if not self._closed and self.app.vault is self.vault and not getattr(self.vault, 'closed', False):
            self._update_recipients()
            self.open()

    def _needs_registry(self):
        if self.action != 'Apply' or self.intent != 'issuance' or not self.selection.currentData():
            return False
        schemer = self.schemas.get(self.selection.currentData())
        return bool(schemer and ipexing.requests_presentation_registry(schemer.sed))

    def _request_authenticated(self):
        schema = self.selection.currentData()
        for (request_id,), record in self.vault.db.requests.getTopItemIter():
            if not record.submitted and (record.sender, record.recipient, record.schema, record.plan, record.ax) == (
                    self.sender.currentData(), self.recipient.currentData(), schema, [[[schema, '/', []]]], None):
                registry = self.vault.rgy.registryByName('request-' + request_id)
                return bool(record.stream or (registry and self.vault.rgy.store.head(registry.regk)))
        return False

    def _finished(self, *_):
        if self._closed:
            return
        self._closed = True
        if self._repair_dialog is not None:
            self._repair_dialog.reject()
        self.vault.signals.doer_event.disconnect(self._request_event)
        if (not self._request_submitted and self._request_doer is not None
                and self._request_doer in self.vault.doers):
            self.vault.remove([self._request_doer])

    def _request_event(self, name, event, data):
        if (name != 'RequestCredential' or self._request_doer is None
                or data.get('request') != self._request_doer.request_id):
            return
        if self.app.vault is not self.vault or getattr(self.vault, 'closed', False):
            return
        if event == 'submitted':
            self._request_submitted = True
            self.accept()
            self.submitted.emit(data['said'])
        elif event == 'progress':
            self.progress.setText({
                'creating': 'Creating your presentation registry…',
                'witnessing': 'Waiting for the witness to approve registry setup…',
                'publishing': 'Registry created. Publishing and verifying your registry…',
                'sending': 'Registry setup complete. Sending your request…',
            }[data['stage']])
            self.progress.show()
            self.fit_content(self.width())
        elif event == 'failed':
            authenticated = self._request_authenticated()
            self.progress.hide()
            if self._auth_panel:
                self._auth_panel.setEnabled(True)
                self._auth_panel.setVisible(not authenticated)
                self.auth_notice.setVisible(not authenticated)
            self.send_button.setText('Retry request')
            self.send_button.setEnabled(True)
            self.fit_content(self.width())
            status = 'Registry created. ' if authenticated else ''
            self.show_error(f"{status}Your request has not been sent. {data['error']}")

    def _send(self):
        if self.registry_wait.pending is not None:
            return
        if self.app.vault is not self.vault or getattr(self.vault, 'closed', False):
            self.error.setText('This vault is closed.')
            self.error.show()
            return
        self.clear_error(resize_dialog=False)
        self.send_button.setEnabled(False)
        try:
            hab = self.vault.hby.habByPre(self.sender.currentData())
            if hab is None:
                raise ValueError('Choose your identifier')
            if copy := self._copies.get(self.selection.currentData()):
                peers = sedi.copy_recipients(self.vault, [copy.aid])[copy.aid]
                if peers != copy.recipients:
                    raise ValueError('This copy was used elsewhere. Reopen the offer to choose an identity.')
            if prepare_messaging(self, self.app, hab, self._send, self._messaging_error):
                return
            selection = {'schema' if self.action == 'Apply' else 'credential_said': self.selection.currentData()}
            if self.action == 'Apply':
                said = self.selection.currentData()
                selection['disclosure_plan'] = (self._requests[said].disclosure_plan(said)
                                                if self.intent == 'presentation' else [[[said, '/', []]]])
                # Save requested schemas only once the user commits to sending.
                for said, _, _ in selection['disclosure_plan'][0]:
                    if self.vault.hby.db.schema.get((said,)) is None:
                        self.vault.hby.db.schema.pin((said,), self.schemas[said])
                if self._needs_registry():
                    codes = []
                    if self._auth_panel and not self._request_authenticated():
                        valid, codes, error = self._auth_panel.validate_authentication_codes()
                        if not valid:
                            raise ValueError(error)
                    self._request_doer = ipexing.RequestCredentialDoer(
                        self.vault, hab, self.recipient.currentData(), codes=codes, **selection)
                    for field in (self.sender, self.recipient, self.selection, self.preview):
                        field.setEnabled(False)
                    self.send_button.setText('Preparing request…')
                    self.error.clear()
                    self.error.hide()
                    self.progress.clear()
                    self.progress.hide()
                    self.registry_notice.hide()
                    self.auth_notice.hide()
                    if self._auth_panel:
                        self._auth_panel.setEnabled(False)
                        self._auth_panel.hide()
                        for field in self._auth_panel.passcode_fields.values():
                            field.setText('')
                    self.vault.extend([self._request_doer])
                    return
            else:
                if not self._issuer_delivery:
                    plan, message, _ = self._offers[self.selection.currentData()].prepare()
                    selection.update(disclosure_plan=plan, message=message)
            said = ipexing.start(self.vault, hab, self.recipient.currentData(), self.action, **selection)
            self.accept()
            self.submitted.emit(said)
        except Exception as error:
            if isinstance(error, credentialing.RegistryCheckPending):
                self.error.hide()
                self.registry_wait.wait(error)
                return
            self.send_button.setEnabled(True)
            self.show_error(str(error))

    def _messaging_error(self, message):
        self.error.setText(message)
        self.error.show()
        self.send_button.setEnabled(True)
        self.fit_content(self.width())
