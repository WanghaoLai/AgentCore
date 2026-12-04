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
        return self._encrypt(plaintext, f"agentcore:v1:{tenant}:{owner}:{credential}")

    def decrypt(
        self, ciphertext: str, *, tenant: str, owner: str, credential: str
    ) -> str:
        return self._decrypt(ciphertext, f"agentcore:v1:{tenant}:{owner}:{credential}")

    def encrypt_task_input(self, plaintext: str, *, tenant: str, owner: str, task: str):
        return self._encrypt(
            plaintext, f"agentcore:task-input:v1:{tenant}:{owner}:{task}"
        )

    def decrypt_task_input(
        self, ciphertext: str, *, tenant: str, owner: str, task: str
    ):
        return self._decrypt(
            ciphertext, f"agentcore:task-input:v1:{tenant}:{owner}:{task}"
        )

    def encrypt_workflow_output(
        self, plaintext: str, *, tenant: str, owner: str, task: str, step: str
    ):
        return self._encrypt(
            plaintext, f"agentcore:workflow-output:v1:{tenant}:{owner}:{task}:{step}"
        )

    def decrypt_workflow_output(
        self, ciphertext: str, *, tenant: str, owner: str, task: str, step: str
    ):
        return self._decrypt(
            ciphertext, f"agentcore:workflow-output:v1:{tenant}:{owner}:{task}:{step}"
        )

    def encrypt_artifact(self, plaintext: str, *, scope: tuple[str, ...]) -> str:
        return self._encrypt(
            plaintext, "agentcore:workflow-artifact:v1:" + ":".join(scope)
        )

    def decrypt_artifact(self, ciphertext: str, *, scope: tuple[str, ...]) -> str:
        return self._decrypt(
            ciphertext, "agentcore:workflow-artifact:v1:" + ":".join(scope)
        )

    def _encrypt(self, plaintext: str, binding: str) -> str:
        nonce = os.urandom(12)
        return base64.urlsafe_b64encode(
            nonce + self._cipher.encrypt(nonce, plaintext.encode(), binding.encode())
        ).decode()

    def _decrypt(self, ciphertext: str, binding: str) -> str:
        try:
            data = base64.urlsafe_b64decode(ciphertext)
            return self._cipher.decrypt(data[:12], data[12:], binding.encode()).decode()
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
        return await resolve_model_secret(db, row, identity, vault(request))
    return None


async def resolve_model_secret(db, row, identity, credential_vault: CredentialVault):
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
                credential_vault.decrypt(
                    credential.ciphertext,
                    tenant=credential.tenant_id,
                    owner=credential.owner_user_id,
                    credential=credential.id,
                )
            )
        except RuntimeError:
            raise HTTPException(409, {"code": "credential_unavailable"}) from None
    return None
