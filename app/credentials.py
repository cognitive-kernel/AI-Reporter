"""OS keyring and explicit authenticated-encryption file vault for SQL credentials."""
import base64
import json
import os
import tempfile
import threading
from pathlib import Path

import keyring
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM


class CredentialStoreError(RuntimeError):
    """Raised when the configured credential vault is unavailable."""


_VAULT_LOCK = threading.RLock()


class CredentialStore:
    """Store SQL Server passwords in OS keyring or an encrypted external vault file."""

    def __init__(
        self,
        service_prefix="AI-Reporter/SQLServer",
        account_name="password",
        master_key="",
        vault_path=None,
    ):
        self.service_prefix = service_prefix.rstrip("/")
        self.account_name = str(account_name or "").strip()
        if not self.account_name:
            raise ValueError("account_name is required")
        self.vault_path = Path(vault_path).expanduser() if vault_path else None
        self._aes = None
        key = str(master_key or "").strip()
        if key:
            try:
                decoded = base64.b64decode(
                    key.encode("ascii"), altchars=b"-_", validate=True
                )
            except (ValueError, UnicodeEncodeError) as exc:
                raise ValueError("master_key must be valid URL-safe base64") from exc
            if len(decoded) != 32:
                raise ValueError("master_key must decode to exactly 32 bytes")
            if self.vault_path is None:
                raise ValueError("vault_path is required when master_key is configured")
            self._aes = AESGCM(decoded)
            self._initialize_encrypted_vault()

    def _initialize_encrypted_vault(self):
        try:
            self.vault_path.parent.mkdir(parents=True, exist_ok=True)
            if not self.vault_path.exists():
                self._write_vault({})
            try:
                os.chmod(self.vault_path, 0o600)
            except OSError:
                # Windows ACLs and container volume permissions are managed externally.
                pass
        except CredentialStoreError:
            raise
        except Exception as exc:
            raise CredentialStoreError(
                f"Unable to initialize encrypted credential vault ({type(exc).__name__})"
            ) from exc

    def _read_vault(self):
        with _VAULT_LOCK:
            try:
                if not self.vault_path.exists():
                    return {}
                raw = self.vault_path.read_text(encoding="utf-8")
                value = json.loads(raw)
                if not isinstance(value, dict) or value.get("version") != 1:
                    raise ValueError("unsupported vault format")
                entries = value.get("entries")
                if not isinstance(entries, dict):
                    raise ValueError("invalid vault entries")
                return entries
            except Exception as exc:
                raise CredentialStoreError(
                    f"Unable to read encrypted credential vault ({type(exc).__name__})"
                ) from exc

    def _write_vault(self, entries):
        with _VAULT_LOCK:
            temporary_path = None
            try:
                self.vault_path.parent.mkdir(parents=True, exist_ok=True)
                payload = json.dumps(
                    {"version": 1, "entries": entries},
                    ensure_ascii=False,
                    separators=(",", ":"),
                )
                with tempfile.NamedTemporaryFile(
                    mode="w",
                    encoding="utf-8",
                    dir=str(self.vault_path.parent),
                    prefix=f".{self.vault_path.name}.",
                    suffix=".tmp",
                    delete=False,
                ) as temporary:
                    temporary_path = Path(temporary.name)
                    temporary.write(payload)
                    temporary.flush()
                    os.fsync(temporary.fileno())
                try:
                    os.chmod(temporary_path, 0o600)
                except OSError:
                    pass
                os.replace(temporary_path, self.vault_path)
                try:
                    os.chmod(self.vault_path, 0o600)
                except OSError:
                    pass
            except Exception as exc:
                if temporary_path is not None:
                    try:
                        temporary_path.unlink(missing_ok=True)
                    except OSError:
                        pass
                raise CredentialStoreError(
                    f"Unable to write encrypted credential vault ({type(exc).__name__})"
                ) from exc

    def _service_name(self, source_id):
        value = str(source_id or "").strip()
        if not value or any(char in value for char in "\x00\r\n"):
            raise ValueError("A valid source_id is required")
        return f"{self.service_prefix}/{value}"

    def _entry_key(self, service):
        return f"{service}\x00{self.account_name}"

    def _aad(self, service):
        return self._entry_key(service).encode("utf-8")

    @staticmethod
    def _vault():
        try:
            backend = keyring.get_keyring()
            if getattr(backend, "priority", 0) <= 0:
                raise CredentialStoreError(
                    "No secure operating-system credential backend is available"
                )
            return keyring
        except CredentialStoreError:
            raise
        except Exception as exc:
            raise CredentialStoreError(
                f"Unable to access the operating-system credential vault ({type(exc).__name__})"
            ) from exc

    def _decrypt_entry(self, entry_key, entry):
        nonce = base64.b64decode(
            entry["nonce"].encode("ascii"), altchars=b"-_", validate=True
        )
        ciphertext = base64.b64decode(
            entry["ciphertext"].encode("ascii"), altchars=b"-_", validate=True
        )
        return self._aes.decrypt(nonce, ciphertext, str(entry_key).encode("utf-8")).decode("utf-8")

    def set(self, source_id, password):
        service = self._service_name(source_id)
        if not isinstance(password, str) or not password:
            raise ValueError("password must be a non-empty string")
        if self._aes is not None:
            with _VAULT_LOCK:
                nonce = os.urandom(12)
                ciphertext = self._aes.encrypt(
                    nonce, password.encode("utf-8"), self._aad(service)
                )
                entries = self._read_vault()
                try:
                    for existing_key, existing_entry in entries.items():
                        self._decrypt_entry(existing_key, existing_entry)
                except (InvalidTag, UnicodeDecodeError, KeyError, ValueError, TypeError) as exc:
                    raise CredentialStoreError(
                        "Credential vault authentication failed; check the master key."
                    ) from exc
                entries[self._entry_key(service)] = {
                    "nonce": base64.urlsafe_b64encode(nonce).decode("ascii"),
                    "ciphertext": base64.urlsafe_b64encode(ciphertext).decode("ascii"),
                }
                self._write_vault(entries)
            return
        try:
            self._vault().set_password(service, self.account_name, password)
        except CredentialStoreError:
            raise
        except Exception as exc:
            raise CredentialStoreError(
                f"Unable to save the source credential ({type(exc).__name__})"
            ) from exc

    def get(self, source_id):
        service = self._service_name(source_id)
        if self._aes is not None:
            entry = self._read_vault().get(self._entry_key(service))
            if entry is None:
                return None
            try:
                return self._decrypt_entry(self._entry_key(service), entry)
            except (InvalidTag, UnicodeDecodeError, KeyError, ValueError, TypeError) as exc:
                raise CredentialStoreError(
                    "Credential vault authentication failed; check the master key."
                ) from exc
        try:
            return self._vault().get_password(service, self.account_name)
        except CredentialStoreError:
            raise
        except Exception as exc:
            raise CredentialStoreError(
                f"Unable to read the source credential ({type(exc).__name__})"
            ) from exc

    def delete(self, source_id):
        service = self._service_name(source_id)
        if self._aes is not None:
            with _VAULT_LOCK:
                entries = self._read_vault()
                removed = entries.pop(self._entry_key(service), None) is not None
                if removed:
                    self._write_vault(entries)
                return removed
        try:
            vault = self._vault()
            try:
                vault.delete_password(service, self.account_name)
                return True
            except keyring.errors.PasswordDeleteError:
                return False
        except CredentialStoreError:
            raise
        except Exception as exc:
            raise CredentialStoreError(
                f"Unable to delete the source credential ({type(exc).__name__})"
            ) from exc
