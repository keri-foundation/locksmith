"""Keep credential inventory rows in sync with their vault and signing keys."""
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QToolButton

from locksmith.ui import colors
from locksmith.ui.toolkit.tables import PaginatedTableWidget
from locksmith.ui.toolkit.widgets import LocksmithInvertedButton
from locksmith.ui.vault.shared.base_list_page import BaseListPage


class CredentialTable(PaginatedTableWidget):
    """Sort and page the originals. Keep expanded copies directly below their original."""

    def __init__(self, **kwargs):
        self.expanded = set()
        super().__init__(**kwargs)

    def set_credentials(self, rows, copies, *, reset_page):
        """Keep unmatched credentials visible if their original is no longer in the vault."""
        if reset_page:
            self.expanded.clear()
        for primary, _, child in sorted(copies, key=lambda item: item[1]):
            parent = rows.get(primary)
            if not parent:
                continue
            if 'SAID' in child:
                rows.pop(child['SAID'])
            parent.setdefault('_copies', []).append(child)
        for row in rows.values():
            if children := row.get('_copies'):
                row['_search'] = ' '.join(value for child in children for value in child.values()
                                          if isinstance(value, str))
        self.set_static_data(list(rows.values()), reset_page=reset_page)

    def _on_search_changed(self, search_term):
        self.expanded = {row['SAID'] for row in self._static_data
                         if search_term and search_term.lower() in row.get('_search', '').lower()}
        super()._on_search_changed(search_term)

    def _display_data(self, data):
        rows = []
        for row in data:
            rows.append(row)
            if row.get('_copies') and row['SAID'] in self.expanded:
                rows.extend(row['_copies'])
        super()._display_data(rows)
        for index, row in enumerate(rows):
            if row.get('_copies'):
                button = QToolButton()
                button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
                count = len(row['_copies'])
                label = f"{row['Credential']} · {count} {'copy' if count == 1 else 'copies'}"
                button.setText(label if 'Recipient' in row else row['Credential'])
                button.setAutoRaise(True)
                button.setCheckable(True)
                button.setStyleSheet('QToolButton { background: transparent; border: none; text-align: left; }'
                                     f'QToolButton:hover, QToolButton:focus {{ background: {colors.BACKGROUND_SELECTION}; }}')
                button.setChecked(row['SAID'] in self.expanded)
                button.setArrowType(Qt.ArrowType.DownArrow if button.isChecked() else Qt.ArrowType.RightArrow)
                button.setAccessibleName(label)
                button.setToolTip('Show or hide copies')
                button.clicked.connect(lambda checked, key=row['SAID']: self._expand(key, checked))
                self.table.item(index, 0).setText('')
                self.table.setCellWidget(index, 0, button)
            if not row['_actions']:
                self.table.removeCellWidget(index, self.columns.index('Actions'))
            if action := row.get('_inline'):
                button = LocksmithInvertedButton(action)
                button.setToolTip(row['Status_tooltip'])
                button.clicked.connect(lambda _, r=row: self.row_action_triggered.emit(r, r['_inline']))
                column = self.columns.index('Status')
                self.table.item(index, column).setText('')
                self.table.setCellWidget(index, column, button)

    def _expand(self, key, checked):
        if checked:
            self.expanded.add(key)
        else:
            self.expanded.discard(key)
        self.refresh()


class CredentialInventoryPage(BaseListPage):

    """Subclasses load their rows and name the events that change inventory."""

    def __init__(self, parent):
        super().__init__(parent)
        self.parent = parent
        self.app = parent.app
        self._vault = None
        self._signers = {}
        self._pending_refresh = None  # A hidden refresh retains its reset_page option.
        self._timer = QTimer(self, interval=1000)
        self._timer.timeout.connect(self._check_signers)

    def set_vault_name(self, vault_name):
        self._unbind()
        vault = getattr(self.app, 'vault', None)
        if vault and vault.hby and not getattr(vault, 'closed', False):
            self._vault = vault
            if signals := getattr(vault, 'signals', None):
                signals.doer_event.connect(self._on_doer_event)
            self._refresh_rows(reset_page=True)

    def _unbind(self):
        if self._vault is not None:
            if signals := getattr(self._vault, 'signals', None):
                signals.doer_event.disconnect(self._on_doer_event)
            self._vault = None
            self.table.set_static_data([])
        self._signers.clear()
        self._pending_refresh = None

    def _current_vault(self):
        if self._vault is not None and (self._vault is not getattr(self.app, 'vault', None)
                                        or getattr(self._vault, 'closed', False)):
            self._unbind()
        return self._vault

    def _refresh_rows(self, *, reset_page=False):
        if self._current_vault() is None:
            return
        reset_page = reset_page or bool(self._pending_refresh)
        if not self.isVisibleTo(self.window()):
            self._pending_refresh = reset_page
            return
        self._pending_refresh = None
        self._load_rows(reset_page=reset_page)

    def _on_doer_event(self, name, event, data):
        if ((name, event) in self.inventory_events
                or (name, event) == ('RegistrySync', 'registry_loaded') and data['changed']):
            self._refresh_rows()

    def _watch_signers(self, credentials):
        # A signature-only credential requires the issuer's current signing keys.
        issuers = {item['sad']['i'] for item in credentials if item['status'].get('auth') == 'signature'}
        self._signers = {pre: self.app.vault.hby.kevers[pre].lastEst for pre in issuers}

    def _check_signers(self):
        vault = self._current_vault()
        if not vault or not self._signers:
            return
        if any((kever := vault.hby.kevers.get(pre)) is None or kever.lastEst != last
               for pre, last in self._signers.items()):
            self._signers.clear()
            self._load_rows()

    def showEvent(self, event):
        super().showEvent(event)
        if self._pending_refresh is not None:
            self._refresh_rows()
        else:
            self._check_signers()
        self._timer.start()

    def hideEvent(self, event):
        self._timer.stop()
        super().hideEvent(event)
