"""Operating-system credential vault adapter for independent SQL Server sources.

Only opaque source identifiers are used to scope credentials. Secret values are
never written to the application's SQLite stores or returned by this module.
"""
import keyring


class CredentialStoreError(RuntimeError):
    """Raised when the operating-system credential vault is unavailable."""


class CredentialStore:
    """Store one SQL Server password per registered source in the OS vault."""

    def __init__(self, service_prefix="AI-Reporter/SQLServer"):
        self.service_prefix = service_prefix.rstrip("/")

    def _service_name(self, source_id):
        value = str(source_id or "").strip()
        if not value or any(char in value for char in "\x00\r\n"):
            raise ValueError("A valid source_id is required")
        return f"{self.service_prefix}/{value}"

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

    def set(self, source_id, password):
        service = self._service_name(source_id)
        if not isinstance(password, str) or not password:
            raise ValueError("password must be a non-empty string")
        try:
            self._vault().set_password(service, "password", password)
        except CredentialStoreError:
            raise
        except Exception as exc:
            raise CredentialStoreError(
                f"Unable to save the source credential ({type(exc).__name__})"
            ) from exc

    def get(self, source_id):
        service = self._service_name(source_id)
        try:
            return self._vault().get_password(service, "password")
        except CredentialStoreError:
            raise
        except Exception as exc:
            raise CredentialStoreError(
                f"Unable to read the source credential ({type(exc).__name__})"
            ) from exc

    def delete(self, source_id):
        service = self._service_name(source_id)
        try:
            vault = self._vault()
            try:
                vault.delete_password(service, "password")
                return True
            except keyring.errors.PasswordDeleteError:
                return False
        except CredentialStoreError:
            raise
        except Exception as exc:
            raise CredentialStoreError(
                f"Unable to delete the source credential ({type(exc).__name__})"
            ) from exc
