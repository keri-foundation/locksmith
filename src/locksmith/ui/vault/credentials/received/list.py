# -*- encoding: utf-8 -*-
"""
locksmith.ui.vault.credentials.received.list module

Received credentials list content page (displayed within VaultPage container).
"""
from typing import Dict, Any, TYPE_CHECKING

from PySide6.QtCore import Qt
from PySide6.QtGui import QPalette, QColor
from PySide6.QtWidgets import QVBoxLayout, QSizePolicy, QMessageBox
from keri import help, kering

from locksmith.ui import colors
from locksmith.core import credentialing, ipexing, sedi
from locksmith.ui.vault.credentials.presentation import (
    copy_usage, credential_name, identifier_name, date_label, status_label,
)
from locksmith.ui.toolkit.tables.components import SkewersMenuButton
from locksmith.ui.toolkit.widgets.fields import FloatingLabelComboBox
from locksmith.ui.vault.credentials.inventory import CredentialInventoryPage, CredentialTable
from locksmith.ui.toolkit.widgets import LocksmithButton
from locksmith.ui.vault.credentials.received.accept import AcceptCredentialDialog
from locksmith.ui.vault.credentials.received.delete import DeleteReceivedCredentialDialog
from locksmith.ui.vault.credentials.issued.issue import IssueCredentialDialog
from locksmith.ui.vault.credentials.issued.view import ViewIssuedCredentialDialog

if TYPE_CHECKING:
    from locksmith.ui.vault.page import VaultPage

logger = help.ogler.getLogger(__name__)


def _pending_copies(batch, issuer):
    """Show outstanding requests in authorization order without creating credential actions."""
    for number, aid in enumerate(batch.aids, batch.index + 1):
        if item := batch.pending.get(aid):
            yield batch.primary, number, {
                'Credential': f'    Copy {number}',
                'From': issuer,
                'Status': 'Paused' if item.error else 'Pending',
                'Status_tooltip': item.error,
                '_actions': [],
            }


class ReceivedCredentialsListPage(CredentialInventoryPage):
    """
    Received credentials list content page.

    This is a content-only page that displays within the VaultPage container.
    The VaultPage manages the navigation menu.
    """

    inventory_events = {
        ('Ipex', 'accepted'),
        ('Ipex', 'bulk_authorized'),
        ('Ipex', 'queued'),
        ('Ipex', 'bulk_changed'),
        ('IssueCredentialDoer', 'credential_issued'),
        ('ReceiveCredentialDoer', 'credential_received'),
        ('DeleteReceivedCredential', 'credential_deleted'),
    }

    def __init__(self, parent: "VaultPage" = None):
        """
        Initialize the ReceivedCredentialsListPage.

        Args:
            parent: Parent widget (VaultPage container)
        """
        super().__init__(parent)

        # Ensure widget fills parent
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

        # Create main layout
        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)

        # Set background using palette instead of stylesheet for better control
        palette = self.palette()
        palette.setColor(QPalette.ColorRole.Window, QColor(colors.BACKGROUND_CONTENT))
        self.setPalette(palette)
        self.setAutoFillBackground(True)

        # Create table widget
        self.icon_path = ":/assets/material-icons/in-badge.svg"
        self.table = CredentialTable(
            columns=["Credential", "From", "Status", "Accepted", "Actions"],
            column_widths={"Credential": 220, "Status": 195, "Accepted": 165, "Actions": 50},
            title="Received Credentials",
            icon_path=self.icon_path,
            items_per_page=10,
            show_search=True,
            show_add_button=False,
            separate_toolbar=True,
            row_actions=["View", "Offer", "Additional copies…",
                         "Stop copies", "View exchange history", "Delete"],
            row_actions_callback=lambda row: (row['_actions'], self.table.row_action_icons),
            row_action_icons={
                "View": ":/assets/material-icons/view.svg",
                "Offer": ":/assets/material-icons/share.svg",
                "Additional copies…": ":/assets/material-icons/share.svg",
                "Stop copies": ":/assets/material-icons/close.svg",
                "View exchange history": ":/assets/material-icons/swap_horiz.svg",
                "Delete": ":/assets/material-icons/delete.svg"
            }
        )

        # Connect signals
        self.table.search_changed.connect(self._on_search)
        self.table.page_changed.connect(self._on_page_changed)
        self.table.sort_changed.connect(self._on_sort_changed)
        self.table.row_action_triggered.connect(self._on_row_action)
        self.table.row_clicked.connect(self._on_row_clicked)

        main_layout.addWidget(self.table)

        header = self.table.header
        header.layout().removeItem(header.toolbar_layout)
        header.title_layout.addLayout(header.toolbar_layout)
        header.title_label.setWordWrap(True)
        self.request_credential = LocksmithButton('Request credential…')
        self.request_presentation = LocksmithButton('Request presentation…')
        self.empty_request_credential = LocksmithButton('Request credential…')
        self.empty_request_presentation = LocksmithButton('Request presentation…')
        empty_actions = QVBoxLayout()
        empty_actions.setSpacing(12)
        self.table.empty_state_layout.addLayout(empty_actions)
        for credential_button, presentation_button, layout in (
                (self.request_credential, self.request_presentation, header.toolbar_layout),
                (self.empty_request_credential, self.empty_request_presentation, empty_actions)):
            for button, intent in ((credential_button, 'issuance'), (presentation_button, 'presentation')):
                button.setFixedHeight(47)
                button.clicked.connect(
                    lambda checked=False, intent=intent: self.parent.start_credential_exchange('Apply', intent=intent))
                if layout is empty_actions:
                    button.setFixedWidth(360)
                    layout.addWidget(button, alignment=Qt.AlignmentFlag.AlignCenter)
                else:
                    layout.addWidget(button)

        actions = SkewersMenuButton(actions=['Import credential from file…'])
        actions.setFixedSize(47, 47)
        actions.setAccessibleName('Received credential actions')
        actions.setToolTip('More actions')
        actions.action_triggered.connect(self._on_inventory_action)
        self.inventory = FloatingLabelComboBox('Show')
        self.inventory.addItem('Held credentials', True)
        self.inventory.addItem('Verified presentations', False)
        self.inventory.currentIndexChanged.connect(
            lambda *_: self._refresh_rows(reset_page=True))
        self.table.header.search_layout.addWidget(self.inventory)
        self.table.header.search_layout.addWidget(actions)
        self.setTabOrder(self.table.header.search_input.line_edit, self.inventory.combo_box)
        self.setTabOrder(self.inventory.combo_box, actions)
        self.setTabOrder(actions, self.request_credential)
        self.setTabOrder(self.request_credential, self.request_presentation)

        logger.info("ReceivedCredentialsListPage initialized with table widget")

    def _load_rows(self, *, reset_page=False):
        """
        Load received credentials data from the opened vault.

        This method is called after a vault is opened and hby is available.
        """
        try:
            rows = {}
            children = []
            creds = credentialing.credentials(self.app.vault, received=True)

            groups = sedi.copy_groups(self.app.vault, creds) if self.inventory.currentData() else {}
            batches = {}
            for (said,), batch in self.app.vault.db.bulk.getTopItemIter():
                if batch.primary not in batches or batch.index > batches[batch.primary][1].index:
                    batches[batch.primary] = (said, batch)
            for credential in creds:
                if credential['held'] != self.inventory.currentData():
                    continue
                sad = credential['sad']
                schemer = credential.get("schema") or {}
                status = credential.get("status", {})

                recipient_name = identifier_name(self.app.vault, credential['sender'])
                status_text = status_label(status)
                actions = ['View']
                inline = None
                if status.get('et') in ('issued', 'authenticated'):
                    actions.append('Offer')
                authorization, batch = batches.get(sad['d'], (None, None))
                if sedi.primary_holder(self.app.vault, credential):
                    copies = groups.get(sad['d'], ())
                    ready = sum(copy.active for copy in copies)
                    if not batch or not batch.active:
                        actions.append('Additional copies…')
                        if batch:
                            status_text = f'{ready} {"copy" if ready == 1 else "copies"} available'
                            if batch.stopped and not ready:
                                status_text = 'Stopped'
                    else:
                        actions.append('Stop copies')
                        if not batch.admit:
                            status_text = 'Awaiting approval'
                        elif not batch.requested:
                            status_text = 'Authorized'
                            inline = 'Request copies'
                        else:
                            status_text = f'{ready} of {len(copies) + len(batch.pending)} ready'
                            if batch.error:
                                inline = 'Resume copies'
                            children.extend(_pending_copies(batch, recipient_name))
                cred_dict = {
                    "Credential": credential_name(schemer),
                    "Status_tooltip": batch.error if batch and batch.active and batch.error else status_text,
                    "_authorization": authorization,
                    "_inline": inline,
                    "From": recipient_name,
                    "Status": status_text,
                    "Accepted": date_label(credential['accepted_at']),
                    "SAID": sad['d'],
                    "_actions": actions + ["View exchange history", "Delete"],
                }
                rows[sad['d']] = cred_dict

            for primary, copies in groups.items():
                for copy in copies:
                    child = rows[copy.said]
                    usage = copy_usage(self.app.vault, copy)
                    child['Credential'] = f'    Copy {copy.number} · {usage}'
                    child['Credential_tooltip'] = f'{usage}\n{copy.aid}'
                    children.append((primary, copy.number, child))

            self._watch_signers(creds)
            self.table.set_credentials(rows, children, reset_page=reset_page)
            logger.info(f"Loaded {len(rows)} received credentials")
        except Exception as e:
            logger.exception(f"Error loading received credentials data: {e}")
            self.table.set_static_data([])

    def _on_inventory_action(self, action):
        if action == 'Import credential from file…':
            self._on_accept_credential()

    def _on_accept_credential(self):
        """Handle accept credential button click."""
        logger.info("Accept credential clicked")
        dialog = AcceptCredentialDialog(app=self.app, parent=self.parent)
        dialog.open()

    def _on_row_action(self, row_data: Dict[str, Any], action: str):
        """Handle row action from skewer menu."""
        if 'SAID' not in row_data:  # A pending copy has no credential to open.
            return
        credential_schema = row_data.get('Credential', 'Unknown')
        credential_issuer = row_data.get('Issuer', 'Unknown')
        credential_said = row_data.get('SAID', '')
        logger.info(f"Row action '{action}' triggered for: {credential_schema} <- {credential_issuer}")

        if action == "View exchange history":
            self.parent.show_credential_activity(credential_said, received=True)
        elif action == "Stop copies":
            vault = self._current_vault()
            if vault is None:
                return
            confirm = QMessageBox(QMessageBox.Icon.Question, 'Stop requesting copies?',
                                  'Keep verified copies and retire the unused identifiers. '
                                  'This cannot recall sent messages or revoke the authorization.',
                                  QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel, self)
            confirm.button(QMessageBox.StandardButton.Yes).setText('Stop copies')
            confirm.setDefaultButton(QMessageBox.StandardButton.Cancel)
            confirm.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)

            def finish(result):
                if result == QMessageBox.StandardButton.Yes and self._current_vault() is vault:
                    ipexing.stop_copies(vault, row_data['_authorization'])

            confirm.finished.connect(finish)
            confirm.open()
        elif action in ("Additional copies…", "Request copies", "Resume copies"):
            vault = self._current_vault()
            if vault is None:
                return
            try:
                if action != 'Additional copies…':
                    ipexing.request_copies(vault, row_data['_authorization'])
                    return
                dialog = IssueCredentialDialog(self.app, self.parent, primary=credential_said)
            except (kering.KeriError, ValueError):
                self._refresh_rows()
                return
            dialog.open()
        elif action == "Offer":
            self.parent.start_credential_exchange('Offer', credential_said=credential_said, received=True)
        elif action == "View":
            dialog = ViewIssuedCredentialDialog(icon_path=self.icon_path, app=self.app,
                                                credential_said=credential_said,
                                                parent=self.parent, received=True)
            dialog.open()
        elif action == "Delete":
            # Open delete confirmation dialog
            dialog = DeleteReceivedCredentialDialog(
                schema_name=credential_schema,
                said=credential_said,
                icon_path=self.icon_path,
                app=self.app,
                parent=self.parent
            )
            dialog.open()
        elif action == "Export":
            # TODO: Export credential
            logger.info(f"Export received credential: {credential_schema} (SAID: {credential_said})")
        else:
            logger.info(f"Action '{action}' not yet implemented")
