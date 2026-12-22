"""Authenticated storage for uploaded originals. Only the service reads the pilot key."""
import os
import unicodedata
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF


class UploadStore:
    MAGIC = b"LSP-UPLOAD\x01"

    def __init__(self, root: Path, master_key: bytes):
        self.root = root.resolve()
        if len(master_key) != 32:
            raise ValueError("原件密钥长度无效")
        key = HKDF(algorithm=hashes.SHA256(), length=32, salt=None,
                   info=b"lingshu/research-uploads/v1").derive(master_key)
        self._cipher = AESGCM(key)

    def _context(self, path: Path) -> bytes:
        # Bind each original to its workspace, batch and file path even after restore.
        relative = path.resolve().relative_to(self.root)
        if len(relative.parts) < 3:
            raise ValueError("原件缺少科研库或批次")
        return self.MAGIC + unicodedata.normalize("NFC", relative.as_posix()).encode()

    def write(self, path: Path, raw: bytes) -> None:
        nonce = os.urandom(12)
        encrypted = self._cipher.encrypt(nonce, raw, self._context(path))
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as file:
            file.write(self.MAGIC + nonce + encrypted)

    def read(self, path: Path) -> bytes:
        context = self._context(path)
        data = path.read_bytes()
        offset = len(self.MAGIC)
        if not data.startswith(self.MAGIC) or len(data) < offset + 12 + 16:
            raise ValueError("原件格式无效，请检查配套备份")
        try:
            return self._cipher.decrypt(data[offset:offset+12], data[offset+12:], context)
        except InvalidTag as exc:
            raise ValueError("原件完整性校验失败，请检查配套备份") from exc
