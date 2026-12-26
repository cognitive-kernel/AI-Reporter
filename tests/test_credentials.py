from types import SimpleNamespace

import pytest

from app.credentials import CredentialStore, CredentialStoreError
from app.sqlserver.connection import SqlServerCredentials, _odbc_value


def test_valid_credentials():
    SqlServerCredentials("localhost", "db", "reader", "secret").validate()


@pytest.mark.parametrize("host", ["", "server;UID=admin", "server,1433;PWD=bad", "server\nUID=admin"])
def test_rejects_invalid_host(host):
    with pytest.raises(ValueError):
        SqlServerCredentials(host, "db", "reader", "secret").validate()


def test_odbc_values_escape_closing_braces():
    assert _odbc_value("a}b") == "{a}}b}"


class FakeKeyring:
    def __init__(self):
        self.values = {}
        self.errors = SimpleNamespace(PasswordDeleteError=KeyError)

    def get_keyring(self):
        return SimpleNamespace(priority=1)

    def set_password(self, service, username, password):
        self.values[(service, username)] = password

    def get_password(self, service, username):
        return self.values.get((service, username))

    def delete_password(self, service, username):
        try:
            del self.values[(service, username)]
        except KeyError as exc:
            raise self.errors.PasswordDeleteError from exc


def test_credentials_are_isolated_by_source(monkeypatch):
    import app.credentials as module

    fake = FakeKeyring()
    monkeypatch.setattr(module, "keyring", fake)
    store = CredentialStore()
    store.set("source-a", "secret-a")
    store.set("source-b", "secret-b")

    assert store.get("source-a") == "secret-a"
    assert store.get("source-b") == "secret-b"
    assert store.get("source-c") is None
    assert set(fake.values) == {
        ("AI-Reporter/SQLServer/source-a", "password"),
        ("AI-Reporter/SQLServer/source-b", "password"),
    }


def test_credential_delete_is_idempotent(monkeypatch):
    import app.credentials as module

    fake = FakeKeyring()
    monkeypatch.setattr(module, "keyring", fake)
    store = CredentialStore()

    assert store.delete("source-a") is False
    store.set("source-a", "secret")
    assert store.delete("source-a") is True
    assert store.delete("source-a") is False


def test_credential_store_rejects_invalid_source_or_password():
    store = CredentialStore()

    with pytest.raises(ValueError, match="source_id"):
        store.get("")

    with pytest.raises(ValueError, match="non-empty"):
        store.set("source-a", "")


def test_credential_store_fails_closed_without_os_vault(monkeypatch):
    import app.credentials as module

    monkeypatch.setattr(
        module,
        "keyring",
        SimpleNamespace(get_keyring=lambda: SimpleNamespace(priority=0)),
    )

    with pytest.raises(CredentialStoreError, match="No secure"):
        CredentialStore().get("source-a")


def test_default_sqlserver_credential_store_reads_existing_keyring_entry(monkeypatch):
    import app.credentials as module

    fake = FakeKeyring()
    fake.values[("AI-Reporter/SQLServer", "password")] = "previously-saved-secret"
    monkeypatch.setattr(module, "keyring", fake)

    # Match the default connection store configured by app.main.
    store = CredentialStore(
        service_prefix="AI-Reporter", account_name="password"
    )

    assert store.get("SQLServer") == "previously-saved-secret"
    assert ("AI-Reporter/SQLServer", "password") in fake.values


def test_default_sqlserver_credential_store_reads_recent_account_alias(monkeypatch):
    import app.credentials as module

    fake = FakeKeyring()
    fake.values[("AI-Reporter/SQLServer", "sqlserver-password")] = "recently-saved-secret"
    monkeypatch.setattr(module, "keyring", fake)

    store = CredentialStore(
        service_prefix="AI-Reporter",
        account_name="password",
        fallback_account_names=("sqlserver-password",),
    )

    assert store.get("SQLServer") == "recently-saved-secret"
    assert store.delete("SQLServer") is True
    assert not fake.values


def test_encrypted_vault_falls_back_to_existing_windows_keyring(monkeypatch, tmp_path):
    import base64
    import os
    import app.credentials as module

    fake = FakeKeyring()
    fake.values[("AI-Reporter/SQLServer/source-legacy", "password")] = "legacy-source-secret"
    fake.values[("AI-Reporter/SQLServer", "sqlserver-password")] = "legacy-default-secret"
    monkeypatch.setattr(module, "keyring", fake)

    key = base64.urlsafe_b64encode(os.urandom(32)).decode("ascii")
    source_store = CredentialStore(
        service_prefix="AI-Reporter/SQLServer",
        master_key=key,
        vault_path=tmp_path / "source.vault",
    )
    default_store = CredentialStore(
        service_prefix="AI-Reporter",
        account_name="password",
        fallback_account_names=("sqlserver-password",),
        master_key=key,
        vault_path=tmp_path / "default.vault",
    )

    assert source_store.get("source-legacy") == "legacy-source-secret"
    assert default_store.get("SQLServer") == "legacy-default-secret"

    assert source_store.delete("source-legacy") is True
    assert default_store.delete("SQLServer") is True
    assert not fake.values


def test_encrypted_vault_reads_previous_account_alias(tmp_path):
    import base64
    import os

    key = base64.urlsafe_b64encode(os.urandom(32)).decode("ascii")
    path = tmp_path / "credentials.vault"
    previous = CredentialStore(
        service_prefix="AI-Reporter",
        account_name="sqlserver-password",
        master_key=key,
        vault_path=path,
    )
    previous.set("SQLServer", "previous-account-secret")

    current = CredentialStore(
        service_prefix="AI-Reporter",
        account_name="password",
        fallback_account_names=("sqlserver-password",),
        master_key=key,
        vault_path=path,
    )

    assert current.get("SQLServer") == "previous-account-secret"


def test_encrypted_credential_vault_round_trip_and_ciphertext_at_rest(tmp_path):
    import base64
    import os

    from app.credentials import CredentialStore

    key = base64.urlsafe_b64encode(os.urandom(32)).decode("ascii")
    path = tmp_path / "credentials.vault"
    store = CredentialStore(
        master_key=key, vault_path=path,
        service_prefix="AI-Reporter", account_name="sqlserver-password",
    )
    store.set("SQLServer", "sensitive-password-value")
    assert store.get("SQLServer") == "sensitive-password-value"
    raw = path.read_bytes()
    assert b"sensitive-password-value" not in raw
    assert raw.startswith(b"{")
    assert not raw.startswith(b"SQLite format 3")
    assert store.delete("SQLServer") is True
    assert store.get("SQLServer") is None


def test_encrypted_vault_rejects_wrong_master_key(tmp_path):
    import base64
    import os
    import pytest

    from app.credentials import CredentialStore, CredentialStoreError

    first = base64.urlsafe_b64encode(os.urandom(32)).decode("ascii")
    second = base64.urlsafe_b64encode(os.urandom(32)).decode("ascii")
    path = tmp_path / "credentials.vault"
    CredentialStore(master_key=first, vault_path=path).set("source-1", "secret")
    wrong_key_store = CredentialStore(master_key=second, vault_path=path)
    original_vault = path.read_bytes()
    with pytest.raises(CredentialStoreError, match="master key"):
        wrong_key_store.get("source-1")
    with pytest.raises(CredentialStoreError, match="master key"):
        wrong_key_store.set("source-2", "new-secret")
    assert path.read_bytes() == original_vault
