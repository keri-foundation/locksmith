"""Convert a closed legacy Locksmith keeper to a new directory."""

import argparse
import os
import secrets
import sys
from contextlib import closing
from getpass import getpass
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory

import lmdb
from keri import kering
from keri.app.keeping import Keeper, Manager
from keri.core.signing import Salter

from locksmith.core.crypto import bran_signer, stretch_password_to_passcode

LEGACY_DEFAULT_SALT = Salter(raw=b"0123456789abcdef").qb64


def migrate(source, destination, password, new_password):
    source, destination = source.resolve(), destination.absolute()
    if destination.resolve().is_relative_to(source):
        raise ValueError("Choose a destination outside the source keeper.")
    if destination.exists():
        raise FileExistsError(destination)
    password = password.replace("-", "")
    new_password = new_password.replace("-", "")
    if not new_password:
        raise ValueError("The new passcode must contain a character other than a dash.")

    with TemporaryDirectory(dir=destination.parent) as directory:
        work = Path(directory)
        staging = work / Keeper.TailDirPath / "migration"
        staging.mkdir(parents=True)
        copyfile(source / "data.mdb", staging / "data.mdb")
        with closing(Keeper(name="migration", headDirPath=directory, reopen=True)) as ks:
            if not ks.gbls.get("aeid") or ks.gbls.get("passcodeSalt") is not None:
                raise ValueError("Select a legacy passcode-protected Locksmith keeper.")
            tier = ks.gbls.get("tier")
            old_bran = stretch_password_to_passcode(password, b"NHCtv3Actrddf8jC")
            manager = Manager(ks=ks, seed=bran_signer(old_bran, tier).qb64)
            salt = secrets.token_bytes(16)
            signer = bran_signer(stretch_password_to_passcode(new_password, salt), tier)
            manager.updateAeid(signer.verfer.qb64, signer.qb64)

            replaced_root = manager.salt == LEGACY_DEFAULT_SALT
            if replaced_root:
                manager.salt = Salter().qb64
            affected = tuple(
                keys[0]
                for keys, prm in ks.prms.getTopItemIter()
                if prm.salt and manager.decrypter.decrypt(qb64=prm.salt).qb64 == LEGACY_DEFAULT_SALT
            )

            ks.gbls.pin("passcodeSalt", salt.hex())
            # Drop obsolete LMDB pages containing the old authentication data.
            compact = work / "compact"
            compact.mkdir()
            ks.env.copy(str(compact), compact=True)

        compacted = compact / "data.mdb"
        os.chmod(compacted, 0o600)
        destination.mkdir(mode=0o700)
        compacted.replace(destination / "data.mdb")

    return replaced_root, affected


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description=__doc__,
        epilog="Close all wallet and CLI processes using this vault. Leave them closed until "
               "installation is complete. After conversion, move the old keeper directory to a "
               "private backup and put the new directory at its original path. Leave the event "
               "and wallet databases in place. Reopen the wallet and verify its identifiers. "
               "Protect the backup: it retains its original exposure.",
    )
    parser.add_argument("source", type=Path, help="existing keeper directory containing data.mdb")
    parser.add_argument("destination", type=Path, help="new keeper directory in a private location")
    parser.add_argument(
        "--change-passcode",
        action="store_true",
        help="prompt for a new vault passcode instead of reusing the current passcode",
    )
    args = parser.parse_args()
    password = getpass("Current vault passcode: ")
    try:
        if args.change_passcode or not password.replace("-", ""):
            new_password = getpass("New vault passcode: ")
            if new_password != getpass("Confirm new vault passcode: "):
                raise ValueError("New passcodes do not match.")
        else:
            new_password = password
        replaced_root, affected = migrate(args.source, args.destination, password, new_password)
    except (OSError, ValueError, kering.AuthError, lmdb.Error) as exc:
        parser.exit(1, f"Migration failed: {exc}\n")
    print(f"Converted keeper: {args.destination}")
    if replaced_root:
        print("Replaced the default signing root for future identifiers.", file=sys.stderr)
    if affected:
        print(
            "WARNING: These identifiers still use the old public signing root. "
            "Ordinary Locksmith rotations also derive keys from that root.",
            file=sys.stderr,
        )
        print("Affected keeper prefixes: " + ", ".join(affected), file=sys.stderr)
