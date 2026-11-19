"""Authenticated encryption. The database stores ciphertext, never a recoverable key beside it."""

import base64
import os
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import HTTPException
from pydantic import SecretStr

from app.db.schema import ModelCredential
from app.settings import Settings


class CredentialVault:
    def __init__(self, settings: Settings):
        self.path: Path = settings.data_dir / "credential.key"
        supplied = settings.credential_encryption_key.get_secret_value()
        if supplied:
            encoded = supplied
        else:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            try:
                descriptor = os.open(
                    self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600
                )
            except FileExistsError:
                pass
            else:
                with os.fdopen(descriptor, "w") as handle:
                    handle.write(
                        base64.urlsafe_b64encode(
                            AESGCM.generate_key(bit_length=256)
                        ).decode()
                    )
            encoded = self.path.read_text().strip()
        try:
            key = base64.b64decode(encoded, altchars=b"-_", validate=True)
            if len(key) != 32:
                raise ValueError
        except (ValueError, TypeError):
            raise RuntimeError(
                "Invalid credential encryption key; expected base64-encoded 32 bytes"
            ) from None
        self._cipher = AESGCM(key)

    def encrypt(
        self, plaintext: str, *, tenant: str, owner: str, credential: str
    ) -> str:
        nonce = os.urandom(12)
        aad = f"agentcore:v1:{tenant}:{owner}:{credential}".encode()
        return base64.urlsafe_b64encode(
            nonce + self._cipher.encrypt(nonce, plaintext.encode(), aad)
        ).decode()

    def decrypt(
        self, ciphertext: str, *, tenant: str, owner: str, credential: str
    ) -> str:
        try:
            data = base64.urlsafe_b64decode(ciphertext)
            aad = f"agentcore:v1:{tenant}:{owner}:{credential}".encode()
            return self._cipher.decrypt(data[:12], data[12:], aad).decode()
        except (ValueError, InvalidTag, UnicodeError):
            raise RuntimeError(
                "Stored credential cannot be decrypted; restore the encryption key or replace the credential"
            ) from None


def vault(request):
    if not hasattr(request.app.state, "credential_vault"):
        request.app.state.credential_vault = CredentialVault(
            getattr(request.app.state, "settings", None) or Settings()
        )
    return request.app.state.credential_vault


async def model_secret(db, row, identity, request):
    if row.credential_id:
        credential = await db.get(ModelCredential, row.credential_id)
        if (
            credential is None
            or credential.owner_user_id != identity.user_id
            or credential.tenant_id != identity.tenant_id
        ):
            raise HTTPException(404, "Resource not found")
        if credential.key_version != "v1":
            raise HTTPException(409, {"code": "credential_unavailable"})
        try:
            return SecretStr(
                vault(request).decrypt(
                    credential.ciphertext,
                    tenant=credential.tenant_id,
                    owner=credential.owner_user_id,
                    credential=credential.id,
                )
            )
        except RuntimeError:
            raise HTTPException(409, {"code": "credential_unavailable"}) from None
    return None
