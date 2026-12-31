"""Credential exchanges, decisions, and retained delivery state for one vault."""
import json
from datetime import datetime
from functools import cache
from time import monotonic
from collections.abc import Mapping

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import (
    QHBoxLayout, QHeaderView, QLabel, QScrollArea, QStackedWidget, QTabBar, QTextEdit,
    QSizePolicy, QToolButton, QVBoxLayout, QWidget,
)
from keri.help import helping
from keri.core import SerderACDC
from keri.peer import exchanging

from locksmith.core import credentialing, ipexing, sedi
from locksmith.core.habbing import list_eligible_local_identifiers
from locksmith.ui.vault.credentials.schema.add import AddSchemaDialog
from locksmith.ui.vault.shared.messaging import prepare_messaging
from locksmith.ui import colors
from locksmith.ui.toolkit.tables import PaginatedTableWidget
from locksmith.ui.toolkit.tables.components import SkewersMenuButton
from locksmith.ui.toolkit.widgets import LocksmithButton, LocksmithDialog, LocksmithInvertedButton
from locksmith.ui.toolkit.widgets.collapsible import CollapsibleSection
from locksmith.ui.toolkit.widgets.fields import FloatingLabelComboBox
from locksmith.ui.vault.credentials.received.accept_grant import AcceptGrantDialog
from locksmith.ui.vault.credentials.issued.issue import IssueCredentialDialog
from locksmith.ui.vault.credentials.disclosure import DisclosureSelection, RegistryCheckWait
from locksmith.ui.vault.credentials.compose import ComposePresentationDialog, can_compose
from locksmith.ui.vault.credentials.issued.view import ViewIssuedCredentialDialog
from locksmith.ui.vault.credentials.presentation import (
    attribute_label, attribute_view, consent_action, credential_details, credential_name, details_section,
    identifier_details, identifier_name, identity_context, offer_summary, request_details, rules_text,
)
from locksmith.ui.vault.shared.base_list_page import BaseListPage
from locksmith.ui.vault.remotes.add import AddRemoteIdentifierDialog


# Leave time in each Qt turn for user input and drawing.
ScanSeconds = 0.008


def action_dot(parent=None):
    dot = QLabel(parent)
    dot.setFixedSize(8, 8)
    dot.setStyleSheet(f'background: {colors.BLUE_ACCENT}; border: none; border-radius: 4px;')
    dot.setAccessibleName('Needs attention')
    dot.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
    return dot


from locksmith.ui.vault.shared.witness_auth_mixin import WitnessAuthenticationPanel

class ActivityTable(PaginatedTableWidget):
    def _display_empty_state(self):
        super()._display_empty_state()
        self.table.hide()

    def _create_empty_state(self):
        label = QLabel('No credential exchanges yet.')
        label.setStyleSheet(f'color: {colors.TEXT_SECONDARY}; padding: 12px 0;')
        label.setFixedHeight(48)
        return label

    def _display_data(self, data):
        super()._display_data(data)
        action_column = self.columns.index('Actions')
        self.table.horizontalHeader().setSectionResizeMode(action_column, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(action_column, 260 if any(row['_actions'] for row in data) else 70)
        for index, row in enumerate(data):
            status = self.table.item(index, self.columns.index('Status'))
            status.setText({'Admit': 'Accepted', 'Spurn': 'Declined', 'Expired': 'Expired'}[row['Status']]
                           if row['_finished'] else row['_outcome'])
            status.setToolTip(row['_outcome'])
            if row['_actions']:
                actions, icons = self.row_actions_callback(row)
                cell = QWidget()
                layout = QHBoxLayout(cell)
                layout.setContentsMargins(8, 0, 8, 0)
                button = LocksmithInvertedButton(row['_review'])
                button.clicked.connect(lambda checked=False, r=row: self.row_action_triggered.emit(r, 'Review'))
                layout.addWidget(button)
                menu = SkewersMenuButton(actions=actions, action_icons=icons)
                menu.action_triggered.connect(lambda action, r=row: self.row_action_triggered.emit(r, action))
                layout.addWidget(menu)
                self.table.setCellWidget(index, action_column, cell)
            if row['_finished']:
                status.setForeground(QColor(colors.SUCCESS_TEXT if row['Status'] == 'Admit' else colors.TEXT_SECONDARY))
            if not row['_attention']:
                continue
            item = self.table.item(index, 0)
            item.setText('')
            item.setData(Qt.ItemDataRole.UserRole, row['Credential'])
            item.setData(Qt.ItemDataRole.AccessibleTextRole, row['Credential'] + ', needs attention')
            cell = QWidget()
            cell.setStyleSheet('background: transparent;')
            cell.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            layout = QHBoxLayout(cell)
            layout.setContentsMargins(5, 0, 5, 0)
            layout.setSpacing(8)
            name = QLabel(row['Credential'])
            name.setTextFormat(Qt.TextFormat.PlainText)
            name.setStyleSheet('font-weight: bold; letter-spacing: 0px;')
            layout.addWidget(name)
            layout.addWidget(action_dot())
            layout.addStretch()
            self.table.setCellWidget(index, 0, cell)


class ActivityTabs(QTabBar):
    """Keep each indicator eight pixels after its tab text."""

    def __init__(self):
        super().__init__()
        self.setExpanding(False)
        self.setDrawBase(False)
        self.dots = []
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.setMinimumHeight(40)
        for title in ('Outgoing', 'Incoming'):
            index = self.addTab(title)
            slot = QWidget()
            slot.setFixedSize(16, 16)
            dot = action_dot(slot)
            dot.move(4, 4)
            self.setTabButton(index, QTabBar.ButtonPosition.RightSide, slot)
            self.dots.append(dot)


class CredentialActivityPage(BaseListPage):
    attention_changed = Signal(bool)

    def __init__(self, parent):
        super().__init__(parent)
        self.app = parent.app
        self.wallet_page = parent
        self.vault = None
        self._selected = None
        # Delivery cues can arrive on successive scheduler turns.
        self._refresh_timer = QTimer(self, singleShot=True, interval=50)
        self._changed_messages = set()
        self._history_timer = QTimer(self, singleShot=True)
        self._history_timer.timeout.connect(self._read_history)
        self._history_scan = None
        self._pending_exchange = None
        self._refresh_timer.timeout.connect(self._refresh_changed)
        self._response_dialog = None
        self._rows = []
        self._credential_filter = None
        palette = self.palette()
        palette.setColor(QPalette.ColorRole.Window, QColor(colors.BACKGROUND_CONTENT))
        self.setPalette(palette)
        self.setAutoFillBackground(True)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.stack = QStackedWidget()
        layout.addWidget(self.stack)
        self.tables, self.tabs, self.dots = [], [], []
        self.history_tables, self.history_headings, self.active_headings = [], [], []
        self._history_expanded = [None, None]
        self.scope_labels, self.clear_buttons = [], []
        for direction, counterparty in enumerate(('To', 'From')):
            table = ActivityTable(
                columns=['Credential', counterparty, 'Status', 'Updated', 'Actions'],
                column_widths={'Credential': 240, counterparty: 160, 'Updated': 180, 'Actions': 70},
                title='Credential Activity', icon_path=':/assets/material-icons/swap_horiz.svg',
                items_per_page=10, add_button_text='Refresh', row_actions=['View'],
                row_actions_callback=self._get_row_actions, parent=self)
            tabs = ActivityTabs()
            tabs.setStyleSheet(f'''QTabBar {{ background: transparent; }}
                QTabBar::tab {{ padding: 10px 16px; margin-right: 8px; font-size: 14px;
                    background: transparent; border: none; border-bottom: 2px solid transparent;
                    color: {colors.TEXT_SECONDARY}; }}
                QTabBar::tab:selected {{ border-bottom-color: {colors.PRIMARY}; color: {colors.TEXT_PRIMARY}; }}
                QTabBar::tab:hover {{ background: {colors.BACKGROUND_SELECTION}; }}''')
            tabs.setCurrentIndex(direction)
            tabs.currentChanged.connect(self._set_direction)
            table.header.layout().setContentsMargins(0, 0, 0, 16)
            table.header.add_button.setStyleSheet(f'''QPushButton {{ background: transparent;
                color: {colors.TEXT_PRIMARY}; border: 1px solid {colors.BORDER}; border-radius: 6px;
                padding: 8px 16px; }} QPushButton:hover {{ background: {colors.BACKGROUND_SELECTION}; }}''')
            table.layout().insertWidget(1, tabs, alignment=Qt.AlignmentFlag.AlignLeft)
            scope = QHBoxLayout()
            scope_label = QLabel()
            scope_label.setTextFormat(Qt.TextFormat.PlainText)
            clear = LocksmithInvertedButton('Show all exchanges')
            clear.clicked.connect(self._clear_credential_filter)
            scope.addWidget(scope_label)
            scope.addStretch()
            scope.addWidget(clear)
            table.layout().insertLayout(2, scope)
            heading = QLabel('In progress')
            heading.setStyleSheet('font-weight: bold; padding: 24px 0 8px;')
            table.layout().insertWidget(3, heading)
            history = ActivityTable(columns=table.columns, column_widths=table.column_widths,
                title='Exchange history', items_per_page=10, show_add_button=False,
                row_actions=['View'], row_actions_callback=self._get_row_actions, parent=self)
            history.header.hide()
            history.layout().setContentsMargins(0, 0, 0, 0)
            history_heading = QToolButton()
            history_heading.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
            history_heading.setCheckable(True)
            history_heading.setStyleSheet(f'''QToolButton {{ font-weight: bold; padding: 16px 0 8px;
                border: none; background: transparent; color: {colors.TEXT_PRIMARY}; }}''')
            history_heading.toggled.connect(lambda expanded, i=direction: self._toggle_history(i, expanded))
            table.layout().insertWidget(table.layout().count() - 1, history_heading)
            table.layout().insertWidget(table.layout().count() - 1, history)
            table.search_changed.connect(history._on_search_changed)
            table.search_changed.connect(lambda _, i=direction: self._update_sections(i))
            for view in (table, history):
                view.table.verticalHeader().setDefaultSectionSize(66)
                view.row_clicked.connect(self._on_row_clicked)
                view.row_action_triggered.connect(self._on_row_action)
            table.add_clicked.connect(self.refresh)
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setFrameShape(QScrollArea.Shape.NoFrame)
            scroll.setPalette(palette)
            scroll.viewport().setPalette(palette)
            table.setPalette(palette)
            scroll.setWidget(table)
            self.stack.addWidget(scroll)
            self.tables.append(table)
            self.history_tables.append(history)
            self.history_headings.append(history_heading)
            self.active_headings.append(heading)
            self.scope_labels.append(scope_label)
            self.clear_buttons.append(clear)
            self.tabs.append(tabs)
            self.dots.append(tabs.dots)

        content = QWidget()
        body = QVBoxLayout(content)
        body.setContentsMargins(0, 12, 0, 0)
        body.setSpacing(16)
        body.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.summary = QLabel()
        self.summary.setTextFormat(Qt.TextFormat.PlainText)
        self.summary.setWordWrap(True)
        body.addWidget(self.summary)
        self.details = QTextEdit()
        self.details.setReadOnly(True)
        self.details.setAccessibleName('Exchange details')
        protocol = self.protocol = CollapsibleSection(title='Exchange details')
        protocol_layout = QVBoxLayout()
        protocol_layout.addWidget(self.details)
        protocol.set_content_layout(protocol_layout)
        body.addWidget(protocol)
        self.response_buttons = QHBoxLayout()
        self.messages_field = FloatingLabelComboBox(label_text='Message to send')
        self.messages = self.messages_field.combo_box
        self.messages.setAccessibleName('Message to send')
        body.addWidget(self.messages_field)
        self.retry_button = LocksmithButton('Retry sending')
        self.retry_button.clicked.connect(self._retry_selected)
        self.messages.currentIndexChanged.connect(self._update_retry)
        body.addWidget(self.retry_button)
        close = LocksmithInvertedButton('Close')
        self.view_credential_button = LocksmithInvertedButton('View credential')
        self.view_credential_button.clicked.connect(self._view_credential)
        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        buttons.addWidget(self.view_credential_button)
        buttons.addStretch()
        buttons.addWidget(close)
        buttons.addLayout(self.response_buttons)
        self._detail_dialog = LocksmithDialog(self, title='Credential exchange',
                                             content=content, buttons=buttons)
        self._detail_dialog.resize(560, 280)
        self.details.setMinimumHeight(230)
        protocol.update_content_height()
        self._detail_dialog.register_collapsible_section(protocol)
        close.clicked.connect(self._detail_dialog.close)
        self._show_details(None)

    @property
    def table(self):
        return self.tables[self.stack.currentIndex()]

    def _set_direction(self, index):
        self.stack.setCurrentIndex(index)
        for tabs in self.tabs:
            tabs.blockSignals(True)
            tabs.setCurrentIndex(index)
            tabs.blockSignals(False)

    def _clear_credential_filter(self):
        self._credential_filter = None
        self.refresh()

    def _update_sections(self, index):
        table, history = self.tables[index], self.history_tables[index]
        self.active_headings[index].setText(f'In progress ({table.total_items})')
        self.active_headings[index].setVisible(bool(table.total_items))
        heading = self.history_headings[index]
        expanded = self._history_expanded[index]
        if expanded is None:
            expanded = not table.total_items or bool(table.current_search or self._credential_filter)
        heading.setText(f'History ({history.total_items})')
        heading.setVisible(bool(history.total_items))
        heading.blockSignals(True)
        heading.setChecked(expanded)
        heading.blockSignals(False)
        heading.setArrowType(Qt.ArrowType.DownArrow if expanded else Qt.ArrowType.RightArrow)
        history.setVisible(bool(history.total_items) and expanded)
        table.empty_state.setText('No matching exchanges.' if table.current_search else
                                  'No exchanges for this credential.' if self._credential_filter else
                                  'No credential exchanges yet.')
        table.empty_state.setVisible(not table.total_items and not history.total_items)

    def _toggle_history(self, index, expanded):
        self._history_expanded[index] = expanded
        self._update_sections(index)

    def _view_credential(self):
        row = next((row for row in self._rows if row['_key'] == self._selected), None)
        if not row or not row['_inventory_said'] or not self._current_vault():
            return
        self._detail_dialog.close()
        grant = next((exn.said for exn in reversed(row['messages']) if exn.route == '/ipex/grant'), None)
        self._credential_dialog = ViewIssuedCredentialDialog(
            icon_path=':/assets/material-icons/out-badge.svg', app=self.app,
            credential_said=row['_inventory_said'], parent=self.wallet_page,
            received=row['_inventory_received'], grant_said=grant)
        self._credential_dialog.open()

    def set_vault_name(self, vault_name):
        self._detail_dialog.close()
        if self._response_dialog is not None:
            self._response_dialog.close()
        if self.vault is not None:
            self.vault.signals.doer_event.disconnect(self._on_doer_event)
        self.vault = self.app.vault
        self._pending_exchange = None
        self._selected = None
        self._credential_filter = None
        self._history_expanded = [None, None]
        for table in self.tables + self.history_tables:
            table.current_page = 1
        if self._rows:
            self._display_rows([[], []])
        if self.vault is not None:
            self.vault.signals.doer_event.connect(self._on_doer_event)
        self.refresh()

    def showEvent(self, event):
        super().showEvent(event)
        if self.vault is not self.app.vault:
            self.set_vault_name('')
        else:
            self.refresh()

    def _on_doer_event(self, doer_name, event_type, data):
        if doer_name == 'Ipex':
            self._changed_messages.add(data.get('said'))
            if self._history_scan is None and not self._refresh_timer.isActive():
                self._refresh_timer.start()

    def _refresh_changed(self):
        # Existing messages can change transport or acceptance state. A new
        # message can also connect previously incomplete chains.
        changed = self._changed_messages
        self._changed_messages = set()
        if not self._current_vault():
            self.refresh()
            return
        kramer = self.vault.kvy.kramer
        cutoff = None
        if kramer and kramer.enabled:
            policy = self.vault.hby.db.kramCTYP.get('~')
            cutoff = helping.nowUTC().timestamp() - policy.xl / 1000
        roots, unknown = set(), changed.copy()
        for row in self._rows:
            matches = changed.intersection(message.said for message in row['messages'])
            if cutoff is not None and row['_opened'] is not None and row['_opened'] < cutoff:
                roots.add(row['root'])
            if matches:
                roots.add(row['root'])
                unknown.difference_update(matches)
        if unknown:
            self.refresh()
            return
        self._history_scan = self._scan_history(roots)
        self._read_history()

    def _scan_history(self, roots=None):
        rows = [[], []]
        if roots is None:
            roots = (None,)  # One unfiltered history scan.
        else:
            for row in self._rows:
                if row['root'] not in roots:
                    rows[row['_key'][1]].append(row)
        for batch in self._exchange_rows(roots):
            for row in batch:
                rows[row['_key'][1]].append(row)
            yield
        return rows

    def _current_vault(self):
        return (self.vault is not None and self.vault is self.app.vault
                and not getattr(self.vault, 'closed', False) and self.vault.db.opened)

    def _name(self, pre):
        return identifier_name(self.vault, pre)

    def _credential(self, chain):
        for exn in reversed(chain):
            origins = exn.sad['a'].get('o', [])
            if not origins:
                continue
            for nest in exchanging.loadParsedNestedSubstreams(self.vault.hby, exn.said):
                if nest.serder.said != origins[0]:
                    continue
                schema = nest.serder.schema
                if isinstance(schema, Mapping):
                    return credential_name(schema), nest.serder.sad
                schemer = self.vault.hby.db.schema.get((schema,))
                return credential_name(schemer.sed) if schemer else origins[0], nest.serder.sad
        for exn in reversed(chain):
            schema = ipexing.request_schema(exn)
            schemer = (self.vault.hby.db.schema.get((schema,)) or credentialing.builtin_schemas().get(schema)
                       if schema else None)
            if schemer:
                return credential_name(schemer.sed), None
        return 'Credential request', None

    def _exchange_rows(self, roots):
        """Yield the local rows for each record checked, including empty batches."""
        name = cache(self._name)
        for root in roots:
            for exchange in ipexing.iter_exchanges(self.vault, root_said=root):
                if exchange is None:
                    yield ()
                    continue
                batch = []
                chain = exchange['messages']
                tip = chain[-1] if chain else None
                title, credential = self._credential(chain) if chain else ('Saved exchange', None)
                stamp = tip.sad['dt'] if tip else ''
                try:
                    date = helping.fromIso8601(stamp).astimezone()
                    updated, sort_date = date.strftime('%b %d, %Y %H:%M'), date.timestamp()
                except (ValueError, TypeError):
                    updated, sort_date = stamp or '—', 0
                opened = (helping.fromIso8601(chain[0].stamp).timestamp()
                          if tip and not exchange['problem'] and tip.route not in ('/ipex/admit', '/ipex/spurn') else None)
                for index, role in enumerate(('sender', 'recipient')):
                    pre = exchange[role]
                    if pre not in self.vault.hby.prefixes and not (index == 0 and not pre and not chain):
                        continue
                    actions = exchange['actions'] if tip and tip.sad['ri'] == pre else []
                    interrupted = [(keys, receipt) for keys, receipt in exchange['receipts']
                                   if keys[0] == pre and receipt.status != 'accepted']
                    if exchange.get('issuing') and exchange['problem'] and not exchange.get('expired'):
                        actions = ['Resume issuance']
                    if interrupted:
                        actions = ['Resume acceptance']
                    submission = exchange['submissions'].get(tip.said) if tip else None
                    blocked = bool(tip and tip.pre == pre and submission and submission.status in ('blocked', 'failed'))
                    expired = bool(exchange.get('expired')) and not interrupted
                    finished = expired or bool(tip and tip.route in ('/ipex/admit', '/ipex/spurn')
                                              and not interrupted and not exchange['problem']
                                              and (tip.pre != pre or submission and submission.status == 'submitted'))
                    tip_said = tip.said if tip else ''
                    archive_key = (exchange['root'], str(index))
                    archive_tip = self.vault.db.archived_exchanges.get(archive_key)
                    if archive_tip is not None and archive_tip != tip_said:
                        # A later message ended that choice.
                        self.vault.db.archived_exchanges.rem(archive_key)
                    archived = not finished and not interrupted and archive_tip == tip_said
                    origins = {said for exn in chain for said in exn.sad['a'].get('o', [])}
                    # A holder can send a credential from Received inventory.
                    received_first = bool(index) or (credential is not None and credential['i'] != pre)
                    inventory_said, inventory_received = next(
                        ((said, received) for received in (received_first, not received_first) for said in origins
                         if (self.vault.db.accepted if received else self.vault.db.issued).get((said,))),
                        (None, False))
                    grant = next((exn for exn in reversed(chain) if exn.route == '/ipex/grant'), None)
                    if grant is not None:
                        inventory_said = grant.sad['a']['o'][0]
                    row = dict(exchange, Credential=title, To=name(exchange['recipient']),
                               From=name(exchange['sender']), Status=tip.route.rsplit('/', 1)[-1].title() if tip else 'Unavailable',
                               Updated=updated, Updated_tooltip='Signed date of the latest IPEX stage: ' + stamp,
                               _credential=credential, _key=(exchange['root'], index), _vault=self.vault,
                               _actions=actions, _attention=not (finished or archived) and bool(actions or blocked or exchange['problem']),
                               _tip=tip_said, _archived=archived, _interrupted=interrupted, _finished=finished, _origins=origins,
                               _inventory_said=inventory_said, _inventory_received=inventory_received,
                               _updated=sort_date, _opened=opened)
                    row['_review'] = ('Resume issuance' if actions == ['Resume issuance'] else
                                      'Resume acceptance' if interrupted else
                                      {'Apply': 'Review request', 'Offer': 'Review offer',
                                       'Agree': 'Send credential', 'Grant': 'Review credential'}.get(row['Status'], 'Review'))
                    row['_outcome'] = self._outcome(row)
                    if expired:
                        row['Status'] = 'Expired'
                    batch.append(row)
                yield batch

    def refresh(self, *_):
        self._refresh_timer.stop()
        self._changed_messages.clear()
        self._history_timer.stop()
        self._history_scan = None
        if not self._current_vault():
            self._display_rows([[], []])
            return
        self._history_scan = self._scan_history()
        self._read_history()

    def _read_history(self):
        if not self._current_vault():
            self._history_scan = None
            return
        deadline = monotonic() + ScanSeconds
        try:
            while True:
                next(self._history_scan)
                if monotonic() >= deadline:
                    self._history_timer.start(1)
                    return
        except StopIteration as complete:
            self._history_scan = None
            self._display_rows(complete.value)
        except Exception as error:
            self._history_scan = None
            self._pending_exchange = None
            for label in self.scope_labels:
                label.setText(f'Could not load exchange history: {error}')
                label.show()
            return
        if self._pending_exchange is not None:
            self._open_saved_exchange(*self._pending_exchange)
        if self._changed_messages:
            self._refresh_timer.start()

    def _display_rows(self, rows):
        self._rows = rows[0] + rows[1]
        for index, table in enumerate(self.tables):
            ordered = sorted(rows[index], key=lambda row: row['_updated'], reverse=True)
            visible = [row for row in ordered if not self._credential_filter or self._credential_filter in row['_origins']]
            active, history = [], []
            for row in visible:
                (history if row['_finished'] or row['_archived'] else active).append(row)
            table.set_static_data(active, reset_page=False)
            self.history_tables[index].set_static_data(history, reset_page=False)
            self._update_sections(index)
            self.scope_labels[index].setText('Exchanges for this credential' if self._credential_filter else '')
            self.scope_labels[index].setVisible(bool(self._credential_filter))
            self.clear_buttons[index].setVisible(bool(self._credential_filter))
        attention = [any(row['_attention'] for row in direction) for direction in rows]
        for dots in self.dots:
            for index, dot in enumerate(dots):
                dot.setVisible(attention[index])
        self.attention_changed.emit(any(attention))
        self._show_details(next((row for row in self._rows if row['_key'] == self._selected), None))

    def _outcome(self, row):
        if not row['messages']:
            return row['problem']
        tip = row['messages'][-1]
        local = tip.pre == row['sender' if row['_key'][1] == 0 else 'recipient']
        record = row['submissions'].get(tip.said)
        if row['_interrupted']:
            if any(receipt.status == 'preparing' for _, receipt in row['receipts']):
                return 'Waiting for witness receipts before accepting.'
            return 'Acceptance needs to be resumed.'
        if row.get('expired'):
            return 'Start a new request or offer.'
        if row['problem']:
            return row['problem']
        if row.get('issuing'):
            return 'Preparing the authorized copy.'
        if record and local and record.status != 'submitted':
            label = {'pending': 'Queued', 'sending': 'Sending', 'failed': 'Send failed',
                     'blocked': 'Sending blocked'}.get(record.status, record.status)
            if record.status == 'blocked' and record.missing_route:
                label = 'Delivery details needed'
            if record.status == 'failed' and record.attempts <= len(ipexing.SendIpexDoer.RetryDelays):
                label = 'Retrying at ' + datetime.fromtimestamp(record.retry_at).strftime('%H:%M:%S')
            return ('Accepted; acknowledgment: ' if tip.route == '/ipex/admit' else '') + label
        if tip.route == '/ipex/admit':
            if not local:
                return 'Accepted by recipient.'
            return ('Accepted; acknowledgment submitted.' if record else
                    'Accepted; acknowledgment saved. Choose Send acknowledgment to notify the sender.')
        if tip.route == '/ipex/spurn':
            return 'Declined by you.' if local else f'Declined by {self._name(tip.pre)}.'
        if local and not record:
            return 'Saved locally. Sending has not been authorized.'
        return 'Awaiting your decision.' if row['_actions'] else f'Waiting for {self._name(tip.sad["ri"])}.'

    def _get_row_actions(self, row):
        action = 'Review' if row['_actions'] else 'View exchange'
        actions = [action]
        if row['_inventory_said']:
            actions.append('View credential')
        if not row['_finished'] and not row['_interrupted']:
            actions.append('Return to in progress' if row['_archived'] else 'Move to history')
        return actions, {action: ':/assets/material-icons/view.svg',
                         'View credential': ':/assets/material-icons/in-badge.svg'}

    def _show_details(self, row):
        self._selected = row['_key'] if row else None
        while self.response_buttons.count():
            self.response_buttons.takeAt(0).widget().deleteLater()
        selected_message = self.messages.currentData()
        self.messages.blockSignals(True)
        self.messages.clear()
        if row:
            peer = f"To {row['To']}" if row['_key'][1] == 0 else f"From {row['From']}"
            self.summary.setText(f"{row['Credential']}\n{peer}\n{row['problem'] or self._outcome(row)}")
            lines = [row['Credential'], f"From: {row['From']}\nTo: {row['To']}", row['problem']]
            for exn in row['messages']:
                record = row['submissions'].get(exn.said)
                local = exn.pre == row['sender' if row['_key'][1] == 0 else 'recipient']
                delivery = record.status if record else ('Saved locally' if local else 'Received')
                stage = exn.route.rsplit('/', 1)[-1].title()
                lines.append(f"{stage} · {self._name(exn.pre)} · {delivery}\n{exn.sad['a'].get('m', '')}\n"
                             f"Message ID: {exn.said}\nSigned date: {exn.sad['dt']}")
                if record:
                    lines.append(f'Attempts: {record.attempts}\nError: {record.error or "None"}')
                    if exn is row['messages'][-1] and record.status == 'blocked':
                        self.summary.setText(self.summary.text() + '\nSending stopped: ' + record.error)
                if (local and exn is row['messages'][-1]
                        and (record is None or record.status in ('pending', 'failed', 'blocked'))):
                    error = ipexing.exchange_error(self.vault, exn, sending=True)
                    if not error:
                        self.messages.addItem(f'{stage} · {delivery}', exn.said)
                    elif not row['problem'] and (not record or error != record.error):
                        self.summary.setText(self.summary.text() + '\n' + error)
            if not row['messages']:
                for said, record in row['submissions'].items():
                    lines.append(f'Message ID: {said}\n{record.status}\n{record.error}')
            for keys, receipt in row['receipts']:
                lines.append(f'Acceptance: {receipt.status}\n{receipt.error}')
                if receipt.status != 'accepted':
                    self.summary.setText(self.summary.text() + '\nAcceptance incomplete. ' + receipt.error)
                if not receipt.send:
                    lines.append('Acknowledgment saved locally. Sending has not been authorized.')
            if row['_credential']:
                lines.append('Credential attributes:\n' + json.dumps(row['_credential'].get('a', {}), indent=2))
            for action in row['_actions']:
                button = LocksmithButton(action)
                button.clicked.connect(lambda checked=False, r=row, a=action: self._on_row_action(r, a))
                self.response_buttons.addWidget(button)
            if any(record.status == 'blocked' and record.missing_route
                   for record in row['submissions'].values()):
                repair = LocksmithInvertedButton('Import delivery details')
                repair.clicked.connect(self._repair_route)
                self.response_buttons.addWidget(repair)
            self.details.setPlainText('\n\n'.join(line for line in lines if line))
        else:
            self.summary.setText('Select an exchange to see its details.')
            self.details.setPlainText('Select an exchange to see its details.')
        index = self.messages.findData(selected_message)
        if index >= 0:
            self.messages.setCurrentIndex(index)
        self.messages.blockSignals(False)
        self.messages_field.setVisible(self.messages.count() > 1)
        self.retry_button.setVisible(self.messages.count() > 0)
        self.view_credential_button.setVisible(bool(row and row['_inventory_said']))
        self._update_retry()

    def _repair_route(self):
        self._repair_dialog = AddRemoteIdentifierDialog(self.app, self)
        self._repair_dialog.finished.connect(lambda _, vault=self.vault: self._return_from_repair(vault))
        self._detail_dialog.hide()
        self._repair_dialog.open()

    def _return_from_repair(self, vault):
        if self._current_vault() and self.vault is vault:
            self.refresh()
            self._detail_dialog.open()
            self._detail_dialog.fit_content(580)

    def _update_retry(self):
        said = self.messages.currentData()
        record = self.vault.db.outbox.get((said,)) if said and self._current_vault() else None
        exn = self.vault.hby.db.exns.get((said,)) if said and self._current_vault() else None
        self.retry_button.setText('Retry sending' if record else 'Send acknowledgment'
                                  if exn and exn.route == '/ipex/admit' else 'Send saved message')
        incomplete = any((row.get('issuing') and row['_tip'] == said)
                         or any(receipt.status != 'accepted' and receipt.admit == said for _, receipt in row['receipts'])
                         for row in self._rows if row['_key'] == self._selected)
        self.retry_button.setEnabled(bool(said and self._current_vault() and not incomplete
                                          and (record is None or record.status in ('pending', 'failed', 'blocked'))))

    def _retry_selected(self):
        said = self.messages.currentData()
        if not self._current_vault() or not said:
            return
        try:
            record = self.vault.db.outbox.get((said,))
            if record and record.status in ('pending', 'failed', 'blocked'):
                ipexing.retry(self.vault, said)
            elif record is None:
                exn = self.vault.hby.db.exns.get((said,))
                hab = self.vault.hby.habByPre(exn.pre)
                if exn.route == '/ipex/admit':
                    ipexing.admit(self.vault, hab, exn.sad['p'], send=True)
                    if self.vault.db.receipts.get((hab.pre, exn.sad['p'])).status == 'accepted':
                        self.vault.signals.emit_doer_event('Ipex', 'accepted', {'said': said})
                else:
                    stream = exchanging.serializeMessage(self.vault.hby, said)
                    ipexing.submit(self.vault, hab, exn, stream[exn.size:])
            self.refresh()
        except Exception as error:
            self.summary.setText(f'Could not send the saved message: {error}')

    def _on_row_action(self, row, action):
        if row['_vault'] is not self.vault or not self._current_vault():
            return
        root, direction = row['_key']
        current = next((item for batch in self._exchange_rows((root,)) for item in batch
                        if item['_key'] == row['_key']), None)
        if current is None or current['_tip'] != row['_tip']:
            self.refresh()
            return
        row = current
        self._show_details(row)
        if action in ('Move to history', 'Return to in progress'):
            if action not in self._get_row_actions(row)[0]:
                return
            key = (root, str(direction))
            if action == 'Move to history':
                self.vault.db.archived_exchanges.pin(key, row['_tip'])
            else:
                self.vault.db.archived_exchanges.rem(key)
            self.refresh()
            return
        # Reading clears notifications, not the exchange's outstanding decision.
        saids = {exn.said for exn in row['messages']}
        notifier = self.vault.notifier
        unread = [rid for (_, rid), note in notifier.noter.notes.getTopItemIter()
                  if not note.read and note.attrs.get('d') in saids]
        for rid in unread:
            notifier.mar(rid)
        if unread:
            self.vault.signals.emit_doer_event('MailboxListener', 'mark_as_read', {})
        if action == 'View credential':
            self._view_credential()
            return
        default_response = action in ('View', 'View exchange', 'Review') and row['Status'] == 'Apply'
        if action in ('View', 'View exchange', 'Review'):
            if not row['_actions']:
                self._detail_dialog.open()
                self._detail_dialog.fit_content(580)
                return
            action = row['_actions'][0]
        if action not in row['_actions']:
            return
        self._detail_dialog.close()
        if self._response_dialog is not None:
            self._response_dialog.close()
            self._response_dialog.deleteLater()
            self._response_dialog = None
        if action == 'Resume issuance':
            from locksmith.core.signals import DoerSignalBridge
            from locksmith.ui.vault.identifiers.authenticate import WitnessAuthenticationDialog

            request = row['messages'][0]
            hab = self.vault.hby.habByPre(request.sad['ri'])
            estate = hab.kever.lastEst.d

            def resume(data):
                if self._current_vault() and self.vault is row['_vault'] and hab.kever.lastEst.d == estate:
                    try:
                        self.vault.ipex_outbox.resume_issuance(request, data['codes'])
                    except ValueError as ex:
                        self.summary.setText(str(ex))
                    self.refresh()

            if not hab.kever.wits:
                resume({'codes': []})
                return
            bridge = DoerSignalBridge()
            bridge.auth_codes_entered.connect(resume)
            self._response_dialog = WitnessAuthenticationDialog(
                self.app, hab, list(hab.kever.wits), auth_only=True, signals=bridge, parent=self)
        elif action in ('Admit', 'Resume acceptance'):
            said = row['_interrupted'][0][0][1] if row['_interrupted'] else row['messages'][-1].said
            self._response_dialog = AcceptGrantDialog(self.app, self, said, save=False)
        else:
            self._response_dialog = ExchangeResponseDialog(self, row, None if default_response else action)
        self._response_dialog.finished.connect(self.refresh)
        self._response_dialog.open()

    def show_exchange(self, said, *, received=None, open_dialog=True):
        self._credential_filter = None
        self._pending_exchange = None
        if self._current_vault() and (self.vault.db.issued.get((said,)) or self.vault.db.accepted.get((said,))):
            self._credential_filter = said
            self._set_direction(int(received) if received is not None else
                                0 if self.vault.db.issued.get((said,)) else 1)
            self._history_expanded[self.stack.currentIndex()] = True
            self.refresh()
            return
        self._pending_exchange = (said, received, open_dialog)
        self.refresh()

    def _open_saved_exchange(self, said, received, open_dialog):
        self._pending_exchange = None
        for row in self._rows:
            if received is not None and row['_key'][1] != int(received):
                continue
            if said == row['root'] or any(exn.said == said or said in exn.sad['a'].get('o', []) for exn in row['messages']):
                self._set_direction(row['_key'][1])
                if open_dialog:
                    self._on_row_action(row, 'View')
                return


class ExchangeResponseDialog(LocksmithDialog):
    """Review the current exchange and choose its next response."""

    Labels = {'Offer': 'Send offer', 'Grant': 'Send credential',
              'Agree': 'Request these fields', 'Spurn': 'Decline'}
    Help = {'Offer': 'Lets the recipient review the proposed credential delivery or presentation.',
            'Grant': 'Sends the credential values now. The recipient can review them before adding the credential.',
            'Agree': 'You can review the values when the sender shares them.',
            'Spurn': 'This ends the exchange.'}

    def __init__(self, page, row, action):
        self._default_response = action is None
        action = action or row['_actions'][0]
        self.page, self.vault, self.row, self.action = page, page.vault, row, action
        self._selections = {}
        self._composition_draft = {}
        self._disclosure_selection = None
        content = QWidget()
        layout = self.form_layout = QVBoxLayout(content)
        layout.setContentsMargins(0, 10, 0, 0)
        layout.setSpacing(8)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        tip = row['messages'][-1]
        summary = QLabel(f'{page._name(tip.pre)} is offering to share with {page._name(tip.sad["ri"])}'
                         if tip.route == '/ipex/offer'
                         else row['Credential'])
        summary.setTextFormat(Qt.TextFormat.PlainText)
        summary.setStyleSheet('font-size: 18px; font-weight: 600;')
        summary.setWordWrap(True)
        layout.addWidget(summary)
        if tip.route != '/ipex/offer':
            self.identity_context = identity_context(self.vault, tip.sad['ri'], tip.pre, compact=True)
            layout.addWidget(self.identity_context)
        options = QWidget()
        options_layout = QVBoxLayout(options)
        options_layout.setContentsMargins(0, 0, 0, 0)
        self.response = FloatingLabelComboBox('Response')
        for verb in row['_actions']:
            if verb in self.Labels:
                self.response.addItem(self.Labels[verb], verb)
        self.response.setCurrentIndex(self.response.combo_box.findData(action))
        self.response.setVisible(self.response.count() > 2)
        options_layout.addWidget(self.response)
        self.explanation = QLabel()
        self.explanation.setWordWrap(True)
        layout.addWidget(self.explanation)
        self.offer_review = QWidget()
        QVBoxLayout(self.offer_review).setContentsMargins(0, 0, 0, 0)
        self.anchor_notice = QLabel()
        self.anchor_notice.setWordWrap(True)
        self.anchor_notice.setStyleSheet(f'color: {colors.WARNING_TEXT};')
        layout.addWidget(self.anchor_notice)
        (layout if tip.route == '/ipex/offer' else options_layout).addWidget(self.offer_review)
        self.credential_field = FloatingLabelComboBox(label_text='Credential to disclose')
        self.credential = self.credential_field.combo_box
        self.credential.setAccessibleName('Credential to disclose')
        options_layout.addWidget(self.credential_field)
        self.disclosure_choices = QWidget()
        QVBoxLayout(self.disclosure_choices).setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.disclosure_choices)
        self.create_button = LocksmithInvertedButton('Create another credential…')
        self.create_button.clicked.connect(self._create_credential)
        self.change_sources_button = LocksmithInvertedButton('Change source credentials…')
        self.change_sources_button.clicked.connect(self._create_credential)
        options_layout.addWidget(self.change_sources_button)
        self.preview = QWidget()
        QVBoxLayout(self.preview).setContentsMargins(0, 0, 0, 0)
        self.preview.setAccessibleName('Credential details')
        self.credential_details = CollapsibleSection(title='Review credential details')
        preview_layout = QVBoxLayout()
        preview_layout.addWidget(self.preview)
        preview_layout.addWidget(self.create_button, alignment=Qt.AlignmentFlag.AlignLeft)
        self.credential_details.set_content_layout(preview_layout)
        layout.addWidget(self.credential_details)
        self.review_options = details_section('Request, sources and other responses', options)
        layout.addWidget(self.review_options)
        self.send_button = LocksmithButton(self.Labels[action])
        cancel = LocksmithInvertedButton('Close')
        cancel.setVisible(self.response.count() != 2)
        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        buttons.addWidget(cancel)
        decline = self.decline_button = LocksmithInvertedButton('Decline')
        decline.setVisible(self.response.count() == 2 and 'Spurn' in row['_actions'] and action != 'Spurn')
        decline.clicked.connect(self._decline)
        buttons.addWidget(decline)
        buttons.addWidget(self.send_button)
        for button in (cancel, decline, self.send_button, self.create_button, self.change_sources_button):
            consent_action(button)
        title = {'Apply': 'Review request', 'Offer': 'Review offer', 'Agree': 'Send credential'}.get(
            row['Status'], 'Credential exchange')
        super().__init__(page, title=title, title_icon=':/assets/material-icons/in-badge.svg',
                         content=content, buttons=buttons, show_overlay=False)
        self.registry_wait = RegistryCheckWait(self, content, self._send, self.show_error, decline=decline)
        self.title_label.setStyleSheet('font-size: 16px;')
        self.error_label.setTextFormat(Qt.TextFormat.PlainText)
        self.error_animation.finished.connect(self._re_enable_scrollbars)
        self.register_collapsible_section(self.credential_details)
        cancel.clicked.connect(self.close)
        self.send_button.clicked.connect(self._send)
        self.credential_field.currentIndexChanged.connect(self._credential_changed)
        self.response.currentIndexChanged.connect(self._select_response)
        self.response.combo_box.activated.connect(self._keep_response_choice)
        self._inventory_timer = QTimer(self, singleShot=True)
        self._inventory_timer.timeout.connect(self._read_choices)
        self._choice_scan = None
        self._preferred_credential = None
        self.finished.connect(self._cancel_choice_scan)
        self._select_response(choose_default=True)

    def _keep_response_choice(self, *_):
        self._default_response = False

    def _credential_changed(self, *_):
        self._choose_default_response()
        self._preview()

    def _choose_default_response(self):
        """Prefer direct delivery of an issuer's exact response to its applicant."""
        tip = self.row['messages'][-1]
        if not self._default_response or tip.route != '/ipex/apply':
            return
        action = 'Offer'
        said = self.credential.currentData()
        sad = self._credentials.get(said, {})
        attrs = sad.get('a')
        if (said and not sad.get('r') and self.vault.db.issued.get((said,)) and sad.get('i') == tip.sad['ri']
                and isinstance(attrs, Mapping) and attrs.get('i') == tip.pre
                and ipexing.request_schema(tip) and 'Grant' in self.row['_actions']):
            try:
                _, artifacts, plan, _ = ipexing._credential_evidence(self.vault, said)
                requested = tip.sad['q']['dp']
                plan[0][0][2] = requested[0][0][2]
                if plan == requested and not artifacts:
                    action = 'Grant'
            except Exception:
                pass  # The disclosure preview reports unavailable evidence.
        self.response.setCurrentIndex(self.response.combo_box.findData(action))

    def _decline(self):
        self.response.setCurrentIndex(self.response.combo_box.findData('Spurn'))
        self._send()

    def _cancel_choice_scan(self, *_):
        self._inventory_timer.stop()
        self._choice_scan = None

    def _select_response(self, *_, selected=None, choose_default=False):
        if selected is not None:
            self._preferred_credential = selected
        elif self._choice_scan is None:
            self._preferred_credential = self.credential.currentData()
        self._cancel_choice_scan()
        self.action = self.response.currentData()
        self.send_button.setText(self.Labels[self.action])
        self.explanation.setText(self.Help[self.action])
        disclose = self.action in ('Offer', 'Grant')
        self.credential_field.setVisible(disclose)
        tip = self.row['messages'][-1]
        anchored = self.action in ('Agree', 'Grant') and tip.sad['a'].get('ax', [False])[0]
        hab = self.vault.hby.habByPre(tip.sad['ri'])
        self._anchor_error = ipexing.anchor_error(hab) if anchored else None
        self.anchor_notice.setText(self._anchor_error or (
            'This rotates your keys and adds a permanent commitment to your key event log.'
            if hab.kever.estOnly else 'This adds a permanent commitment to your key event log.'))
        self.anchor_notice.setVisible(anchored)
        request = self.vault.hby.db.exns.get((tip.sad['p'],)) if tip.route == '/ipex/agree' else tip
        requested = ipexing.request_schema(request)
        schemer = credentialing.request_schemas(self.vault).get(requested) if requested else None
        self._compose = bool(schemer and can_compose(schemer.sed))
        self._can_create = (disclose and tip.route == '/ipex/apply' and requested is not None
                            and tip.sad['ri'] in {item['prefix'] for item in
                                                 list_eligible_local_identifiers(self.page.app)})
        self._credentials = {}
        self.credential_field.blockSignals(True)
        self.credential.clear()
        self.credential_field.blockSignals(False)
        if disclose:
            self._choice_scan = self._credential_choices(tip, requested, choose_default)
            self._read_choices()
        else:
            self._finish_choices()

    def _credential_choices(self, tip, requested, choose_default):
        matches = []
        names = cache(self.page._name)
        addressed_copy = tip.sad['ri'] in sedi.copy_aids(self.vault)
        saids = credentialing.credential_saids(self.vault)
        for index, said in enumerate(saids):
            if self.vault.db.issued.get((said,)) or self.vault.db.accepted.get((said,)):
                view = credentialing.credential(self.vault, said)
                if (view['status']['et'] in ('issued', 'authenticated')
                        and (view['subject'] == tip.sad['ri'] if addressed_copy else not sedi.is_copy(view['sad']))
                        and (not requested or view['schema'].get('$id') == requested)):
                    self._credentials[said] = view['sad']
                    self.credential.addItem(f"{credential_name(view['schema'])} · {names(view['recipient'])} · {said[:8]}…", said)
                    if view['subject'] in (tip.pre, tip.sad['ri']):
                        matches.append(said)
            if index + 1 < len(saids):
                yield
        offered = next((exn.sad['a']['o'][0] for exn in reversed(self.row['messages']) if exn.sad['a'].get('o')), None)
        offer = next((exn for exn in reversed(self.row['messages']) if exn.route == '/ipex/offer'), None)
        previews = exchanging.loadParsedNestedSubstreams(self.vault.hby, offer.said) if offer else []
        if previews and previews[0].serder.sad.get('u') == '':
            offered = None  # A metadata SAID is not an inventory credential identifier.
        choice = offered or self._preferred_credential or (matches[0] if len(matches) == 1 else None)
        self.credential.setCurrentIndex(self.credential.findData(choice) if choice else -1)
        self.credential.setEnabled(not (offered and self.action == 'Grant'))
        self.credential_field.setVisible(not (offered and self.action == 'Grant'))
        return choose_default

    def _read_choices(self):
        if not self.page._current_vault() or self.page.vault is not self.vault:
            self.reject()
            return
        deadline = monotonic() + ScanSeconds
        self.credential_field.blockSignals(True)
        try:
            while True:
                next(self._choice_scan)
                if monotonic() >= deadline:
                    self.credential.setCurrentIndex(-1)
                    self.send_button.setEnabled(False)
                    self.credential.setEnabled(False)
                    self.create_button.hide()
                    self.change_sources_button.hide()
                    self.explanation.setText('Checking saved credentials…')
                    self._inventory_timer.start(1)
                    return
        except StopIteration as complete:
            choose_default = complete.value
        except Exception as error:
            self._choice_scan = None
            self.send_button.setEnabled(False)
            self.show_error(f'Cannot load saved credentials: {error}')
            return
        finally:
            self.credential_field.blockSignals(False)
        self._choice_scan = None
        self._finish_choices()
        if choose_default:
            self._choose_default_response()

    def _finish_choices(self):
        if self._can_create and not self._credentials:
            self.credential_field.hide()
        self.create_button.setVisible(self._can_create and bool(self._credentials) and not self._compose)
        self.change_sources_button.setVisible(self._compose and self._can_create and bool(self._credentials)
                                              and self.action == 'Offer')
        self._preview()

    def _create_credential(self):
        if not self.page._current_vault() or self.page.vault is not self.vault:
            self.show_error('This vault is closed.')
            return
        tip = self.row['messages'][-1]
        if ipexing.exchange_error(self.vault, tip) or self.action not in ipexing.responses(self.vault, tip):
            self._preview()
            return
        schema = ipexing.request_schema(tip)
        if (self.vault.hby.db.schema.get((schema,)) is None
                or self.vault.db.issuers.get((schema,)) != tip.sad['ri']):
            self._schema_dialog = AddSchemaDialog(self.page.app, self.page, request_said=tip.said)
            self._schema_dialog.finished.connect(self._return_from_schema)
            self.hide()
            if self._schema_dialog._request_schema:
                self._schema_dialog._on_load()
            else:
                self._schema_dialog.open()
            return
        self._issue_dialog = (ComposePresentationDialog(self.page, request_said=tip.said,
                                                       draft=self._composition_draft) if self._compose
                              else IssueCredentialDialog(self.page.app, self.page, request_said=tip.said))
        self._issue_dialog.credential_created.connect(self._use_created_credential)
        self._issue_dialog.finished.connect(self._return_from_issuance)
        self.hide()
        self._issue_dialog.open()

    def _return_from_schema(self, result):
        if not self.page._current_vault() or self.page.vault is not self.vault:
            return
        self._select_response()
        if (result == AddSchemaDialog.DialogCode.Accepted
                and self.action in ipexing.responses(self.vault, self.row['messages'][-1])):
            self._create_credential()
        else:
            self.open()

    def _use_created_credential(self, said):
        self._select_response(selected=said, choose_default=True)

    def _return_from_issuance(self, *_):
        if self.page._current_vault() and self.page.vault is self.vault:
            self.open()
            self._preview()

    def _preview(self, *_):
        if self._choice_scan is not None:
            return
        tip = self.row['messages'][-1]
        unavailable = ipexing.exchange_error(self.vault, tip)
        if not unavailable and self.action not in ipexing.responses(self.vault, tip):
            unavailable = 'This exchange has changed. Review its current status.'
        disclose = self.action in ('Offer', 'Grant')
        self._needs_creation = self._can_create and self.credential.currentIndex() < 0
        self.send_button.setText(('Combine credentials' if self._compose else 'Create credential')
                                 if self._needs_creation else self.Labels[self.action])
        self.explanation.setText(
            'Create a credential for this request, then review and send it.'
            if self._needs_creation else self.Help[self.action])
        if self._needs_creation:
            requested = ipexing.request_schema(tip)
            if self.vault.db.issuers.get((requested,)) != tip.sad['ri']:
                self.explanation.setText(
                    'Create a credential for this request, then review and send it. '
                    f'This enables issuance with {self.page._name(tip.sad["ri"])}. '
                    'The requested schema is loaded here if needed.')
        disclosure_error = self._show_credential(
            self._credentials.get(self.credential.currentData()) if disclose and not unavailable else None)
        if disclosure_error:
            self.disclosure_choices.hide()
        self._show_offer()
        compact = self.action == 'Offer' and self._disclosure_selection is not None and not unavailable
        has_options = tip.route == '/ipex/apply' or not self.credential_field.isHidden()
        self.review_options.setVisible(has_options)
        self.review_options.toggle_button.setChecked(has_options and not compact)
        self.explanation.setVisible(not compact)
        self.credential_details.setVisible(disclose and not unavailable and (
            self.preview.layout().count() > 0 or self._can_create and bool(self._credentials)))
        self.credential_details.update_content_height()
        self.send_button.setEnabled(not unavailable and not disclosure_error and not self._anchor_error and (
            self._needs_creation or not disclose or self.credential.currentIndex() >= 0))
        self.create_button.setEnabled(not unavailable)
        self.change_sources_button.setEnabled(not unavailable)
        self.decline_button.setEnabled(not unavailable)
        self.response.setEnabled(not unavailable)
        if unavailable:
            self.credential_field.setEnabled(False)
        error = unavailable or disclosure_error
        if not error and disclose and self.credential.currentIndex() < 0 and not self._needs_creation:
            error = ('Choose a credential for this request.' if self._credentials
                     else 'No authenticated credential is available for this request.')
        self.clear_error(resize_dialog=False)
        self.error_animation.stop()
        self.error_banner.setMaximumHeight(0)
        self.error_label.clear()
        self._base_height = None
        self.fit_content(640)
        if error:
            self.show_error(error)

    def _show_offer(self):
        layout = self.offer_review.layout()
        while layout.count():
            widget = layout.takeAt(0).widget()
            widget.setParent(None)
            widget.deleteLater()
        tip = self.row['messages'][-1]
        self.offer_review.setVisible(self.action == 'Agree' or tip.route == '/ipex/apply')
        if tip.route == '/ipex/apply':
            layout.addWidget(request_details(self.vault, tip))
            return
        if self.action != 'Agree':
            return
        offer = self.row['messages'][-1]
        plan = offer.sad['q']['dp']
        if plan == [[]] and offer.sad.get('p'):
            plan = self.row['messages'][-2].sad['q']['dp']
        if any(paths in ([], ['']) for graph in plan for _, _, paths in graph):
            self.send_button.setText('Request credential')
        summary, supporting = offer_summary(self.vault, plan)
        layout.addWidget(summary)
        layout.addWidget(details_section('Identifier details', identifier_details(offer.pre, offer.sad['ri'])))
        details = QWidget()
        details_layout = QVBoxLayout(details)
        details_layout.setContentsMargins(0, 0, 0, 0)
        if supporting:
            details_layout.addWidget(attribute_view('Supporting information', supporting))
        previews = exchanging.loadParsedNestedSubstreams(self.vault.hby, offer.said)
        issuance = bool(previews and ipexing.issuer_delivery(offer.pre, offer.sad['ri'], previews[0].serder))
        if issuance:
            self.send_button.setText('Agree to credential')
            self.explanation.setText('Review the complete credential and its supporting authority chain. '
                                     'Agreeing requests the authenticated evidence; it does not add the credential yet.')
        if previews:
            details_layout.addWidget(QLabel('Credential preview'))
        for index, nest in enumerate(previews):
            sad = nest.serder.sad
            schema = sad['s']
            schemer = self.vault.hby.db.schema.get((schema,)) if isinstance(schema, str) else None
            schema = schemer.sed if schemer else schema if isinstance(schema, Mapping) else {}
            if isinstance(sad.get('a'), Mapping) or isinstance(sad.get('A'), list):
                details_layout.addWidget(credential_details(self.vault, sad))
                continue
            if index:
                details_layout.addWidget(attribute_view('Linked credential', credential_name(schema)))
            details_layout.addWidget(attribute_view('Declared issuer', self.page._name(sad.get('i'))))
            try:
                definitions = credentialing.attribute_schemas(schema, aggregate='A' in sad)
            except ValueError:
                definitions = []
            fields = dict.fromkeys(attribute_label(name, prop if isinstance(prop, Mapping) else {})
                                   for definition in definitions for name, prop in definition.get('properties', {}).items()
                                   if name not in ('d', 'i', 'u'))
            details_layout.addWidget(attribute_view('Fields defined by schema', ', '.join(fields) or 'Field names unavailable.'))
            details_layout.addWidget(attribute_view('Terms', rules_text(sad['r']) if sad.get('r') else 'No rules attached.'))
        if not details_layout.count():
            details_layout.addWidget(attribute_view(None, 'No supporting details included.'))
        layout.addWidget(details_section('Supporting details', details))
        message = offer.sad['a'].get('m') or 'No note included.'
        layout.addWidget(details_section('Sender’s note', attribute_view(None, message)))

    def _show_credential(self, sad):
        choice_layout = self.disclosure_choices.layout()
        while choice_layout.count():
            widget = choice_layout.takeAt(0).widget()
            widget.setParent(None)
            widget.deleteLater()
        self._disclosure_selection = None
        self.disclosure_choices.setVisible(bool(sad) and self.action == 'Offer')
        layout = self.preview.layout()
        while layout.count():
            widget = layout.takeAt(0).widget()
            widget.setParent(None)
            widget.deleteLater()
        if not sad:
            return
        try:
            if self.action == 'Offer':
                request = self.row['messages'][-1]
                credential = SerderACDC(sad=sad)
                issuer_delivery = ipexing.issuer_delivery(request.sad['ri'], request.pre, credential)
                if issuer_delivery:
                    self.disclosure_choices.hide()
                    self.explanation.setText('The complete credential and its supporting authority chain are included '
                                             'in this offer so the recipient can review every value before agreeing.')
                    _, _, plan, nodes = ipexing._credential_evidence(self.vault, sad['d'])
                    self.credential_details.toggle_button.setText('  Review complete credential offer')
                    for _, prefix, _ in plan[0]:
                        layout.addWidget(credential_details(
                            self.vault, ipexing.disclosure_node(nodes, sad['d'], prefix)))
                    return
                self.explanation.setText('Choose what you are willing to share. Optional fields start unchecked. '
                                         'The presentation offer names your choices; their values are sent after agreement.')
                choices = self._selections.setdefault(sad['d'], {})
                self._disclosure_selection = DisclosureSelection(self.vault, sad['d'], choices,
                    requested=request.sad['q'].get('dp', []), issuer_delivery=issuer_delivery)
                choice_layout.addWidget(self._disclosure_selection)
                self._disclosure_selection.show()
                self.credential_details.toggle_button.setText('  Credential options')
                return
            view, artifacts, plan, nodes = ipexing._credential_evidence(self.vault, sad['d'])
            tip = self.row['messages'][-1]
            request = self.vault.hby.db.exns.get((tip.sad['p'],)) if tip.route == '/ipex/agree' else tip
            requested = request.sad['q'].get('dp', [[]])
            if tip.route == '/ipex/apply':
                if ipexing.request_schema(tip):
                    plan[0][0][2] = requested[0][0][2]
                if plan != requested:
                    return 'Send an offer first so the requester can review the linked credential types.'
            _, _, _, nodes = ipexing._disclose_evidence(view, artifacts, nodes, requested)
        except Exception as error:
            self.credential_details.toggle_button.setText('  Credential options')
            return f'Cannot prepare disclosure: {error}'
        self.credential_details.toggle_button.setText('  Review data and terms to share')
        if len(nodes) > 1:
            count = len(nodes) - 1
            timing = 'Their disclosed data and terms are shared with this message.'
            self.explanation.setText(self.explanation.text() +
                f' This includes {count} linked {"credential" if count == 1 else "credentials"}. {timing}')
        for node in nodes.values():
            layout.addWidget(credential_details(self.vault, node))

    def _send(self):
        if self._choice_scan is not None or self.registry_wait.pending is not None:
            return
        if self.page.app.vault is not self.vault or not self.page._current_vault():
            self.show_error('This vault is closed.')
            return
        if self.action not in ipexing.responses(self.vault, self.row['messages'][-1]):
            self._preview()
            self.page.refresh()
            return
        if self._needs_creation:
            self._create_credential()
            return
        try:
            hab = self.vault.hby.habByPre(self.row['messages'][-1].sad['ri'])
            if prepare_messaging(self, self.page.app, hab, self._send, self.show_error):
                return
            codes = self._presentation_codes() if self.action == 'Grant' else []
            if codes is None:
                return
            self.send_button.setEnabled(False)
            plan, message = None, ''
            if self.action == 'Offer' and self._disclosure_selection is not None:
                plan, message, _ = self._disclosure_selection.prepare()
            said = ipexing.respond(self.vault, self.row['messages'][-1].said, self.action,
                                   credential_said=self.credential.currentData(), disclosure_plan=plan, message=message, codes=codes)
            for panel in getattr(self, '_auth_panels', []):
                for field in panel.passcode_fields.values():
                    field.setText('')
            if self.vault.exc.complete(said):
                self.accept()
            else:
                self._pending_said = said
                self.response.setEnabled(False)
                self.credential_field.setEnabled(False)
                self.decline_button.setEnabled(False)
                self.send_button.setText('Preparing presentation…')
                self.vault.signals.doer_event.connect(self._presentation_event)
                self.finished.connect(self._disconnect_presentation)

        except Exception as error:
            if isinstance(error, credentialing.RegistryCheckPending):
                self.clear_error(resize_dialog=False)
                self.registry_wait.wait(error)
                return
            self._preview()
            if not self.error_label.text():
                self.show_error(str(error))
            self.page.refresh()


    def _disconnect_presentation(self, *_):
        self.vault.signals.doer_event.disconnect(self._presentation_event)

    def _presentation_event(self, name, event, data):
        if name != 'Ipex' or data.get('said') != self._pending_said:
            return
        if event == 'queued':
            self.accept()
        elif event == 'preparation_failed':
            self.show_error(data['error'])
            self.send_button.setText('Presentation needs attention')
            self.page.refresh()


    def _presentation_codes(self):
        tip = self.row['messages'][-1]
        request = self.vault.hby.db.exns.get((tip.sad['p'],)) if tip.route == '/ipex/agree' else tip
        said = self.credential.currentData()
        _, _, _, nodes = ipexing.disclosure(self.vault, said, plan=request.sad['q']['dp'])
        required = ipexing.presentation_registries(self.vault, tip.sad['ri'], tip.pre, said,
                                                  [SerderACDC(sad=sad) for sad in nodes.values()])
        habitats = {registry.hab.pre: registry.hab for registry in required.values() if registry.hab.kever.wits}
        state = tuple((pre, hab.kever.lastEst.d) for pre, hab in habitats.items())
        previous = getattr(self, '_auth_habitats', None)
        if previous != state:
            for panel in getattr(self, '_auth_panels', []):
                panel.setParent(None)
                panel.deleteLater()
            self._auth_habitats, self._auth_panels = state, []
            for hab in habitats.values():
                panel = WitnessAuthenticationPanel(self.page.app, hab, list(hab.kever.wits), self)
                panel.layout().setContentsMargins(0, 0, 0, 0)
                self.form_layout.addWidget(panel)
                panel.show()
                self._auth_panels.append(panel)
            if habitats:
                self.send_button.setText('Authenticate and share')
                self.fit_content(self.width())
                return None
        codes = {}
        for panel in self._auth_panels:
            valid, values, error = panel.validate_authentication_codes()
            if not valid:
                raise ValueError(error)
            codes[panel.hab.pre] = values
        return codes
