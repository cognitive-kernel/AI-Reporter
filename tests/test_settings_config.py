import pytest
from pydantic import ValidationError

from app.config.settings import Settings


def test_localhost_mode_does_not_require_api_token():
    settings = Settings(_env_file=None, app_host="127.0.0.1", app_api_token="")
    assert settings.app_auth_required is False


def test_network_bind_requires_long_api_token():
    with pytest.raises(ValidationError, match="APP_API_TOKEN"):
        Settings(_env_file=None, app_host="0.0.0.0", app_api_token="")


def test_authenticated_reverse_proxy_mode_requires_token_even_on_loopback():
    with pytest.raises(ValidationError, match="APP_API_TOKEN"):
        Settings(
            _env_file=None, app_host="127.0.0.1",
            app_auth_required=True, app_api_token="",
        )


def test_prompt_budget_must_fit_inside_model_context():
    with pytest.raises(ValidationError, match="ASSISTANT_PROMPT_BUDGET_TOKENS"):
        Settings(
            _env_file=None, ollama_num_ctx=4096,
            assistant_prompt_budget_tokens=4096,
        )


def test_https_enforcement_requires_api_token():
    with pytest.raises(ValidationError, match="APP_API_TOKEN"):
        Settings(
            _env_file=None, app_host="127.0.0.1",
            app_require_https=True, app_api_token="",
        )


def test_encrypted_vault_master_key_requires_exactly_32_decoded_bytes():
    with pytest.raises(ValidationError, match="32 bytes"):
        Settings(_env_file=None, app_credentials_master_key="dG9vLXNob3J0")


def test_encrypted_vault_master_key_rejects_non_base64_characters():
    with pytest.raises(ValidationError, match="valid URL-safe base64"):
        Settings(_env_file=None, app_credentials_master_key="A" * 40 + "!")
