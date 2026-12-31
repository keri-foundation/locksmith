# -*- encoding: utf-8 -*-

"""
KERI
locksmith.core.basing package

"""

from dataclasses import dataclass, field

from keri.core import SerderACDC
from keri.db import dbing, koming, subing


@dataclass
class OTPSecret:
    vault: str
    secret: str

class OTPSecrets(dbing.LMDBer):

    TailDirPath = "keri/locksmith"
    AltTailDirPath = ".keri/locksmith"
    TempPrefix = "locksmith"

    def __init__(self, name="locksmithOtpSecrets", headDirPath=None, reopen=True, **kwa):
        self.otpSecrets = None

        super(OTPSecrets, self).__init__(name=name, headDirPath=headDirPath, reopen=reopen, **kwa)

    def reopen(self, **kwa):  # type: ignore[override]
        """
        Reopen database and initialize sub-dbs
        """
        super(OTPSecrets, self).reopen(**kwa)

        self.otpSecrets = koming.Komer(db=self, subkey='otpSecrets.', klas=OTPSecret)

        return self.env

@dataclass
class IdentifierMetaInfo:
    """
    Class to track identifier metadata
    """
    prefix: str
    auth_pending: bool

@dataclass
class BrowserPluginSettings:
    """
    Track browser plugin connection settings.

    Stores the Locksmith Identifier (HAD prefix) and Plugin Identifier
    for browser plugin integration.
    """
    locksmith_identifier: str
    locksmith_alias: str
    plugin_identifier: str | None = None


@dataclass
class IssuedCredential:
    raw: str
    blinder: str = ''
    update: str = ''
    stream: str = ''
    witness_threshold: int = 0
    created_at: str = ''


@dataclass
class PendingIssuance:
    raw: str
    recipient: str | None
    inception: str = ''
    salt: str = ''
    anchors: list[str] = field(default_factory=list)


@dataclass
class PresentationProof:
    blinder: str
    update: str


@dataclass
class CredentialRequest:
    sender: str
    recipient: str
    schema: str
    plan: list
    ax: list | None = None
    stream: str = ''
    submitted: bool = False


@dataclass
class GrantKeys:
    registry: str
    stream: str
    seed: str = ''
    salt: str = ''


@dataclass
class CopyAuthorization:
    authorization: str
    credential: str = ''
    primary: str = ''
    index: int = 0
    offer: str = ''
    registry: str = ''
    request: str = ''
    error: str = ''
    grant: str = ''


@dataclass
class RegistryInclusion:
    master: str
    updates: list[str]
    path: str
    blinder: str


@dataclass
class CopyRequest:
    request: str = ''
    offer: str = ''
    registry: str = ''
    agreement: str = ''
    error: str = ''


@dataclass
class BulkIssuance:
    primary: str
    index: int
    aids: list[str]
    admit: str = ''
    requested: bool = False
    stopped: bool = False
    pending: dict[str, CopyRequest] = field(default_factory=dict)
    registries: dict[str, str] = field(default_factory=dict)

    def __post_init__(self):
        for aid in self.aids:
            if aid not in self.registries and aid not in self.pending:
                self.pending[aid] = CopyRequest()

    @classmethod
    def _der(cls, data):
        """Read nested requests and resume vaults saved by the sequential wallet."""
        if isinstance(data['registries'], list):
            accepted = len(data['registries'])
            data['registries'] = dict(zip(data['aids'], data['registries']))
            data.pop('last_admit')
            current = CopyRequest(**{key: data.pop(key) for key in ('request', 'offer', 'registry', 'agreement', 'error')})
            if accepted < len(data['aids']):
                data['pending'] = {data['aids'][accepted]: current}
        else:
            data['pending'] = {aid: CopyRequest(**item) for aid, item in data['pending'].items()}
        return cls(**data)

    @property
    def active(self):
        return not self.stopped and bool(self.pending)

    @property
    def error(self):
        return next((item.error for item in self.pending.values() if item.error), '')


@dataclass
class AcceptedCredential:
    grant: str
    admit: str
    accepted_at: str = ''


@dataclass
class GrantReceipt:
    credential: str
    admit: str = ''
    send: bool = False
    status: str = 'preparing'
    error: str = ''
    issue_copies: bool = False


@dataclass
class ProofingSession:
    citizen: str
    proofer: str
    nonce: str
    expires_at: float
    anchor_sn: int = -1
    anchor_said: str = ''
    receipt: str = ''
    status: str = 'challenge'


@dataclass
class IpexSubmission:
    status: str = 'pending'
    attempts: int = 0
    retry_at: float = 0.0
    error: str = ''
    missing_route: bool = False


@dataclass
class MailboxFrame:
    raw: str


@dataclass
class MailboxMigration:
    until: float
    witnesses: list[str]


@dataclass
class ConnectionRecord:
    """Consecutive connection failures, retained across wallet reopen."""

    attempts: int = 0
    retry_at: float = 0.0
    error: str = ''
    paused: bool = False


class LocksmithBaser(dbing.LMDBer):
    TailDirPath = "keri/rt"
    AltTailDirPath = ".keri/rt"
    TempPrefix = "rt"

    def __init__(self, name="locksmith", headDirPath=None, reopen=True, **kwa):
        """
        Initialize the LocksmithBaser database.

        Args:
            name: Database name (typically the vault name)
            headDirPath: Base directory path for the database
            reopen: Whether to reopen the database on init
            **kwa: Additional keyword arguments passed to LMDBer
        """

        # identifier metadata
        self.idm = None

        # Browser plugin settings
        self.pluginSettings = None

        super(LocksmithBaser, self).__init__(name=name, headDirPath=headDirPath, reopen=reopen, **kwa)

    def reopen(self, **kwa):  # type: ignore[override]
        """
        Reopen database and initialize sub-dbs
        """
        super(LocksmithBaser, self).reopen(**kwa)

        # Identifier metadata storage
        self.idm = koming.Komer(db=self, subkey='.idm', klas=IdentifierMetaInfo)

        # Browser plugin settings storage
        self.pluginSettings = koming.Komer(
            db=self,
            subkey='pluginSettings.',
            klas=BrowserPluginSettings
        )

        # Schema-to-issuer choices and private wallet inventory. Received
        # credentials refer to the evidence retained by Keripy's exchange store.
        self.issuers = subing.Suber(db=self, subkey='issuers.')
        self.issued = koming.Komer(db=self, subkey='issued.', klas=IssuedCredential)
        self.pending_issuances = koming.Komer(db=self, subkey='pendingIssuances.', klas=PendingIssuance)
        self.grant_keys = koming.Komer(db=self, subkey='grantKeys.', klas=GrantKeys)
        self.copy_authorizations = koming.Komer(db=self, subkey='copyAuth.', klas=CopyAuthorization)
        # Preserve ordered assignments when the user deletes an inventory entry.
        self.bulk = koming.Komer(db=self, subkey='bulk.', klas=BulkIssuance)
        self.accepted = koming.Komer(db=self, subkey='accepted.', klas=AcceptedCredential)
        # Supplemental registry openings are separate from the signed Grant.
        self.inclusions = koming.Komer(db=self, subkey='inclusions.', klas=RegistryInclusion)
        self.openings = subing.StructSuber(db=self, subkey='openings.')
        self.receipts = koming.Komer(db=self, subkey='receipts.', klas=GrantReceipt)
        self.proofing = koming.Komer(db=self, subkey='proofing.', klas=ProofingSession)
        # Private creation intent: registry alias -> native inception, not an accepted registry.
        self.registry_creations = subing.SerderSuber(db=self, subkey='rcrt.', klas=SerderACDC)
        # Private request intent: operation ID -> inputs and exact signed Apply.
        # Retain across restart so creation and delivery retries reuse one registry.
        self.requests = koming.Komer(db=self, subkey='crqs.', klas=CredentialRequest)
        # Private presentation proofs: one returned blinder/update per (Grant, registry).
        self.presentations = koming.Komer(db=self, subkey='prpf.', klas=PresentationProof)
        self.outbox = koming.Komer(db=self, subkey='outbox.', klas=IpexSubmission)
        # Activity history choice per exchange root and direction, valid for one message tip.
        self.archived_exchanges = subing.Suber(db=self, subkey='archivedExchanges.')
        self.inbox = koming.Komer(db=self, subkey='inbox.', klas=MailboxFrame)
        self.mailboxMigrations = koming.Komer(db=self, subkey='mailboxMigrations.', klas=MailboxMigration)
        self.connections = koming.Komer(db=self, subkey='connections.', klas=ConnectionRecord)

        return self.env
