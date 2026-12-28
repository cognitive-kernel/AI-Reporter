from pathlib import Path

import pytest
from pydantic import ValidationError

from app.config.settings import PROJECT_ROOT, Settings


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



def test_database_profiling_depth_and_time_budgets_are_configurable():
    settings = Settings(
        _env_file=None,
        scan_profile_sample_rows=64,
        scan_profile_max_seconds=600,
        scan_deep_profile_sample_rows=512,
        scan_deep_profile_max_seconds=120,
        scan_view_profile_max_seconds=180,
    )
    assert settings.scan_profile_sample_rows == 64
    assert settings.scan_profile_max_seconds == 600
    assert settings.scan_deep_profile_sample_rows == 512
    assert settings.scan_deep_profile_max_seconds == 120
    assert settings.scan_view_profile_max_seconds == 180


def test_database_profiling_budgets_reject_unbounded_values():
    with pytest.raises(ValidationError):
        Settings(_env_file=None, scan_profile_sample_rows=501)
    with pytest.raises(ValidationError):
        Settings(_env_file=None, scan_view_profile_max_seconds=901)


def test_default_prompt_budget_uses_available_model_context_with_output_reserve():
    settings = Settings(_env_file=None)
    assert settings.assistant_prompt_budget_tokens == 7424
    assert settings.assistant_prompt_budget_tokens < settings.ollama_num_ctx



def test_dotenv_path_is_anchored_to_project_not_shell_working_directory():
    assert Settings.model_config["env_file"] == PROJECT_ROOT / ".env"


def test_relative_database_path_resolves_to_project_when_launched_elsewhere(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    settings = Settings(_env_file=None, knowledge_db_path=Path("data/knowledge.sqlite3"))
    assert settings.knowledge_db_path == (PROJECT_ROOT / "data" / "knowledge.sqlite3").resolve()
