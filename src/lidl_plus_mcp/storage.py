"""Keep the refresh token in the current user's application data directory."""
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from cryptography.fernet import Fernet, InvalidToken
from filelock import FileLock
from platformdirs import user_data_path

from .lidl.client import SessionExpired


def atomic_write(path: Path, data: bytes) -> None:
    with NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        temporary = Path(handle.name)
        try:
            with handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


class CredentialStore:
    """Hold the lock across both token renewal and storage."""

    def __init__(self, directory: Path | None = None):
        self.directory = directory if directory is not None else user_data_path("lidl-plus-mcp", appauthor=False)
        self.token_path = self.directory / "session.enc"
        self.key_path = self.directory / "session.key"

    def lock(self):
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        if os.name != "nt" and self.directory.stat().st_mode & 0o077:
            raise PermissionError("The session directory must be private.")
        return FileLock(self.directory / "session.lock", timeout=30, mode=0o600)

    def _cipher(self, create: bool = False):
        if create and not self.key_path.exists():
            atomic_write(self.key_path, Fernet.generate_key())
        if os.name != "nt" and self.key_path.stat().st_mode & 0o077:
            raise PermissionError("The session key must be private.")
        return Fernet(self.key_path.read_bytes())

    def read(self):
        if not self.token_path.exists():
            return None
        try:
            return self._cipher().decrypt(self.token_path.read_bytes()).decode()
        except (FileNotFoundError, InvalidToken, ValueError):
            raise SessionExpired("Sign in to Lidl Plus again.") from None

    def save(self, token: str):
        atomic_write(self.token_path, self._cipher(create=True).encrypt(token.encode()))
