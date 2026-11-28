"""Open an encrypted iOS (iTunes / Apple Devices) backup and pull WhatsApp's files out of it, decrypting on the way.
Needs the `[ios]` extra (iphone_backup_decrypt). The backup is only read; everything decrypted goes to a folder the
job chooses. The password comes from the caller (environment variable or file), never a default, and is never logged."""

import os

DOMAIN = "AppDomainGroup-group.net.whatsapp.WhatsApp.shared"
DB = "ChatStorage.sqlite"
MEDIA = "Message/Media/%"


def is_backup(path: str) -> bool:
    return os.path.isfile(os.path.join(path, "Manifest.db")) and os.path.isfile(os.path.join(path, "Manifest.plist"))


def fingerprint(path: str) -> tuple[int, int, str]:
    """(size, mtime_ns, key) of what changes when the phone is backed up again: the manifest and the status file."""
    parts = [os.path.join(path, n) for n in ("Manifest.db", "Status.plist", "Manifest.plist")]
    sts = [os.stat(p) for p in parts if os.path.exists(p)]
    st = sts[0]
    return st.st_size, max(s.st_mtime_ns for s in sts), "|".join(f"{s.st_size}:{s.st_mtime_ns}" for s in sts)


def open_backup(path: str, password: str):
    from iphone_backup_decrypt import EncryptedBackup  # pyright: ignore[reportMissingImports]

    return EncryptedBackup(backup_directory=path, passphrase=password)


def extract_db(backup, dest_dir: str) -> str | None:
    """Decrypt ChatStorage.sqlite into `dest_dir`; its path, or None when the backup holds no WhatsApp database."""
    os.makedirs(dest_dir, exist_ok=True)
    out = os.path.join(dest_dir, DB)
    try:
        backup.extract_file(relative_path=DB, domain_like=DOMAIN, output_filename=out)
    except Exception as e:  # the library raises bare exceptions for a missing file
        if "not found" in str(e).lower() or isinstance(e, FileNotFoundError | KeyError | ValueError):
            return None
        raise
    return out


def extract_media(backup, media_dir: str) -> int:
    """Decrypt WhatsApp's media into `media_dir`, keeping the folder layout (`Message/Media/<chat>/...`); a file that
    is already there and not older than the backup's copy is left alone, so reruns are cheap."""
    os.makedirs(media_dir, exist_ok=True)
    return backup.extract_files(
        relative_paths_like=MEDIA, domain_like=DOMAIN, output_folder=media_dir, preserve_folders=True, incremental=True
    )
