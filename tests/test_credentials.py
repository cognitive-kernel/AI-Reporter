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
