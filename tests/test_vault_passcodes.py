import os
import stat
from contextlib import closing
from pathlib import Path

import pytest
from keri import kering
from keri.acdc.regbasing import RegBaser
from keri.app import configing, habbing, keeping
from keri.core import signing
from keri.db.basing import Baser
from PySide6.QtWidgets import QWidget

from locksmith.core.configing import LocksmithConfig
from locksmith.core.crypto import stretch_password_to_passcode
from locksmith.core.habbing import create_habery, open_hby, vault_bran
from locksmith.db.basing import LocksmithBaser
from locksmith.ui.vaults.create import CreateVaultDialog
from scripts.migrate_keystore import LEGACY_DEFAULT_SALT, migrate


@pytest.fixture(autouse=True)
def vault_directory(tmp_path, monkeypatch):
    for store in (keeping.Keeper, Baser, RegBaser, configing.Configer, LocksmithBaser):
        monkeypatch.setattr(store, "HeadDirPath", str(tmp_path))


@pytest.fixture
def open_wallet(monkeypatch):
    def controller(app, hby, rgy):
        rgy.close()
        return hby, None

    monkeypatch.setattr("locksmith.core.habbing.run_vault_controller", controller)
    return lambda name, bran, salt=None: open_hby(name, "", bran, None, salt=salt)[0]


def test_vault_passcode_isolation_and_plain_guardrails(qapp, tmp_path, monkeypatch, open_wallet):
    config = LocksmithConfig()
    assert not config.salt
    for attr, value in (("base", ""), ("temp", False), ("api_oobi", ""), ("root_oobi", "")):
        monkeypatch.setattr(config, attr, value)
    parent = QWidget()
    salts, aeids, roots, prefixes = set(), set(), set(), set()

    for name in ("first", "second"):
        dialog = CreateVaultDialog(parent=parent, config=config)
        created = []
        dialog.vault_created.connect(created.append)
        dialog.name_field.line_edit.setText(name)
        dialog.passcode_field.line_edit.setText("pass-code")
        dialog.create_button.click()
        assert created == [name]

        with pytest.raises(kering.AuthError):
            open_wallet(name, vault_bran(name, "", "wrong"))
        with closing(open_wallet(name, vault_bran(name, "", "passcode"))) as hby:
            salts.add(hby.ks.gbls.get("passcodeSalt"))
            aeids.add(hby.mgr.aeid)
            root = hby.mgr.salt
            roots.add(root)
            prefixes.add(hby.makeHab(name="same-alias").pre)
            data = Path(hby.ks.path, "data.mdb")
            assert hby.ks.gbls.get("salt") != root
        assert root.encode() not in data.read_bytes()
        with pytest.raises(ValueError, match="already exists"):
            create_habery(name, "", passcode="")
    assert len(salts) == len(aeids) == len(roots) == len(prefixes) == 2

    with pytest.raises(ValueError, match="does not exist"):
        vault_bran("missing", "", "passcode")
    assert not (tmp_path / "keri" / "ks" / "missing").exists()
    with pytest.raises(ValueError, match="create_habery"):
        open_wallet("ghost", "A" * 22)

    with closing(create_habery("plain", "", passcode="")) as hby:
        assert hby.ks.gbls.get("passcodeSalt") is None
    with closing(open_wallet("plain", "A" * 22)) as hby:
        assert not hby.mgr.aeid
    assert vault_bran("plain", "", "ignored") is None


def test_signing_root_overrides_and_demo_open(open_wallet):
    with pytest.raises(ValueError, match="other than a dash"):
        create_habery("separators", "", passcode="---", temp=True)
    with pytest.raises(ValueError, match="16-byte signing salt"):
        create_habery("bad-salt", "", passcode="test", temp=True, salt="123456789012345678901234")

    raw = "fixture-override"
    root = signing.Salter(raw=raw.encode())
    for override in (raw, root.qb64):
        with closing(create_habery("custom", "", passcode="test", temp=True, salt=override)) as hby:
            assert hby.mgr.salt == root.qb64
            assert hby.ks.gbls.get("salt") != root.qb64

    demo_root = signing.Salter().qb64
    with closing(open_wallet("demo", None, salt=demo_root)) as hby:
        assert hby.mgr.salt == demo_root
        prefix = hby.makeHab(name="demo-id").pre
    with closing(open_wallet("demo", None)) as hby:
        assert hby.habByName("demo-id").pre == prefix
        hby.habByPre(prefix).rotate()


def test_legacy_keeper_offline_migration(tmp_path, open_wallet):
    password = "examplepasscode"
    legacy_bran = stretch_password_to_passcode(password, b"NHCtv3Actrddf8jC")

    with closing(habbing.Habery(name="legacy", bran=legacy_bran)) as hby:
        prefix = hby.makeHab(name="alice").pre
        source = Path(hby.ks.path)
        old_root, old_aeid = hby.mgr.salt, hby.mgr.aeid
    original = (source / "data.mdb").read_bytes()
    with pytest.raises(ValueError, match="offline migration"):
        vault_bran("legacy", "", password)

    output = tmp_path / "converted"
    with pytest.raises(kering.AuthError):
        migrate(source, output, "wrong", password)
    assert not output.exists()
    replaced_root, affected = migrate(source, output, "example-passcode", password)
    assert not replaced_root and affected == ()
    if os.name == "posix":
        assert stat.S_IMODE((output / "data.mdb").stat().st_mode) == 0o600
    assert (source / "data.mdb").read_bytes() == original
    assert old_aeid.encode() not in (output / "data.mdb").read_bytes()

    source.rename(tmp_path / "backup")
    output.rename(source)
    with closing(open_wallet("legacy", vault_bran("legacy", "", password))) as hby:
        assert hby.mgr.salt == old_root
        hby.habByPre(prefix).rotate()

    with closing(habbing.Habery(name="legacy-default", bran=legacy_bran, salt=LEGACY_DEFAULT_SALT)) as hby:
        rooted_pre = hby.makeHab(name="alice").pre
        randy_pre = hby.makeHab(name="randy-id", algo="randy").pre
        default_source = Path(hby.ks.path)

    default_out = tmp_path / "converted-default"
    replaced_root, affected = migrate(default_source, default_out, password, "new-passcode")
    assert replaced_root and rooted_pre in affected and randy_pre not in affected

    default_source.rename(tmp_path / "backup-default")
    default_out.rename(default_source)
    with closing(open_wallet("legacy-default", vault_bran("legacy-default", "", "new-passcode"))) as hby:
        assert hby.mgr.salt != LEGACY_DEFAULT_SALT
        hby.habByPre(rooted_pre).rotate()
        bob = hby.makeHab(name="bob")
        assert hby.mgr.decrypter.decrypt(qb64=hby.ks.prms.get(bob.pre).salt).qb64 != LEGACY_DEFAULT_SALT
