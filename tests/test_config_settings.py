from pathlib import Path

import app.config.settings as settings_module
from app.config.settings import Settings


def test_relative_knowledge_path_uses_project_root_when_present(tmp_path, monkeypatch):
    project = tmp_path / "project"
    other = tmp_path / "other"
    (project / "data").mkdir(parents=True)
    other.mkdir()
    existing = project / "data" / "knowledge.sqlite3"
    existing.touch()
    monkeypatch.setattr(settings_module, "PROJECT_ROOT", project)
    monkeypatch.chdir(other)

    settings = Settings(_env_file=None, knowledge_db_path=Path("data/knowledge.sqlite3"))

    assert settings.knowledge_db_path == existing.resolve()


def test_relative_knowledge_path_preserves_existing_working_directory_database(
    tmp_path, monkeypatch
):
    project = tmp_path / "project"
    other = tmp_path / "other"
    project.mkdir()
    (other / "data").mkdir(parents=True)
    existing = other / "data" / "knowledge.sqlite3"
    existing.touch()
    monkeypatch.setattr(settings_module, "PROJECT_ROOT", project)
    monkeypatch.chdir(other)

    settings = Settings(_env_file=None, knowledge_db_path=Path("data/knowledge.sqlite3"))

    assert settings.knowledge_db_path == existing.resolve()


def test_new_relative_knowledge_path_is_created_under_project_root(tmp_path, monkeypatch):
    project = tmp_path / "project"
    other = tmp_path / "other"
    project.mkdir()
    other.mkdir()
    monkeypatch.setattr(settings_module, "PROJECT_ROOT", project)
    monkeypatch.chdir(other)

    settings = Settings(_env_file=None, knowledge_db_path=Path("data/knowledge.sqlite3"))

    assert settings.knowledge_db_path == (project / "data" / "knowledge.sqlite3").resolve()



def test_env_file_is_resolved_from_project_root():
    assert settings_module.Settings.model_config["env_file"] == settings_module.PROJECT_ROOT / ".env"


def test_default_knowledge_database_path_is_absolute():
    settings = Settings(_env_file=None)
    assert settings.knowledge_db_path.is_absolute()
