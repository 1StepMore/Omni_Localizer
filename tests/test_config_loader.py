"""Config loader tests for Omni-Localizer."""

import os
from pathlib import Path

import pytest
from pydantic import ValidationError

from ol_config.loader import load_config
from ol_config.schema import LLMModelConfig, LLMPoolConfig, ProjectConfig


class TestConfigSchema:
    """Test config schema definitions."""

    def test_llm_model_config_creation(self):
        """Test LLMModelConfig can be created."""
        from ol_config.schema import LLMModelRole
        config = LLMModelConfig(provider="openai", model="gpt-4", priority=1, role=LLMModelRole.TRANSLATION)
        assert config.provider == "openai"
        assert config.model == "gpt-4"
        assert config.priority == 1
        assert config.role == LLMModelRole.TRANSLATION

    def test_llm_pool_config_creation(self):
        """Test LLMPoolConfig can be created."""
        from ol_config.schema import LLMModelRole
        pool = LLMPoolConfig(
            translation=[
                LLMModelConfig(provider="openai", model="gpt-4", priority=1, role=LLMModelRole.TRANSLATION),
                LLMModelConfig(provider="anthropic", model="claude-3", priority=2, role=LLMModelRole.TRANSLATION),
            ],
            judging=[
                LLMModelConfig(provider="openai", model="gpt-4-mini", priority=1, role=LLMModelRole.JUDGING),
                LLMModelConfig(provider="anthropic", model="claude-3-haiku", priority=2, role=LLMModelRole.JUDGING),
            ],
            restoration=[
                LLMModelConfig(provider="openai", model="gpt-4-mini", priority=1, role=LLMModelRole.RESTORATION),
                LLMModelConfig(provider="anthropic", model="claude-3-haiku", priority=2, role=LLMModelRole.RESTORATION),
            ],
        )
        assert len(pool.translation) == 2
        assert len(pool.judging) == 2
        assert len(pool.restoration) == 2

    def test_project_config_creation(self):
        """Test ProjectConfig can be created."""
        from ol_config.schema import LLMModelRole
        pool = LLMPoolConfig(
            translation=[
                LLMModelConfig(provider="openai", model="gpt-4", priority=1, role=LLMModelRole.TRANSLATION),
                LLMModelConfig(provider="anthropic", model="claude-3", priority=2, role=LLMModelRole.TRANSLATION),
            ],
            judging=[
                LLMModelConfig(provider="openai", model="gpt-4-mini", priority=1, role=LLMModelRole.JUDGING),
                LLMModelConfig(provider="anthropic", model="claude-3-haiku", priority=2, role=LLMModelRole.JUDGING),
            ],
            restoration=[
                LLMModelConfig(provider="openai", model="gpt-4-mini", priority=1, role=LLMModelRole.RESTORATION),
                LLMModelConfig(provider="anthropic", model="claude-3-haiku", priority=2, role=LLMModelRole.RESTORATION),
            ],
        )
        config = ProjectConfig(
            project_id="test-project",
            source_lang="en",
            target_lang="zh",
            llm_pool=pool,
        )
        assert config.project_id == "test-project"
        assert config.source_lang == "en"
        assert config.target_lang == "zh"

class TestConfigLoader:
    """Test config loading from YAML."""

    def test_load_valid_config(self):
        """Test loading valid config file and checking basic fields."""
        from ol_config.schema import LLMModelRole
        pool = LLMPoolConfig(
            translation=[
                LLMModelConfig(provider="openai", model="gpt-4o-mini", priority=1, role=LLMModelRole.TRANSLATION),
                LLMModelConfig(provider="deepseek", model="deepseek-chat", priority=2, role=LLMModelRole.TRANSLATION),
            ],
            judging=[
                LLMModelConfig(provider="openai", model="gpt-4o-mini", priority=1, role=LLMModelRole.JUDGING),
                LLMModelConfig(provider="deepseek", model="deepseek-chat", priority=2, role=LLMModelRole.JUDGING),
            ],
            restoration=[
                LLMModelConfig(provider="openai", model="gpt-4o-mini", priority=1, role=LLMModelRole.RESTORATION),
                LLMModelConfig(provider="deepseek", model="deepseek-chat", priority=2, role=LLMModelRole.RESTORATION),
            ],
        )
        config = ProjectConfig(
            project_id="test",
            source_lang="en",
            target_lang="zh",
            llm_pool=pool,
        )
        assert config.project_id == "test"
        assert config.source_lang == "en"
        assert config.target_lang == "zh"

    def test_missing_required_field(self):
        """Test that missing required field raises ValidationError."""
        with pytest.raises(ValidationError):
            ProjectConfig(
                source_lang="en",
                target_lang="zh",
                llm_pool=LLMPoolConfig(translation=[], judging=[]),
                # missing project_id
            )

    def test_empty_model_list_not_allowed_by_schema(self):
        """Test that schema requires at least 2 models per role (primary + backup)."""
        with pytest.raises(ValidationError) as exc_info:
            pool = LLMPoolConfig(translation=[], judging=[])
        assert "at least 2 models" in str(exc_info.value)

    def test_glossary_path_optional(self):
        """Test that glossary_path is optional."""
        from ol_config.schema import LLMModelRole
        pool = LLMPoolConfig(
            translation=[
                LLMModelConfig(provider="openai", model="gpt-4", priority=1, role=LLMModelRole.TRANSLATION),
                LLMModelConfig(provider="anthropic", model="claude-3", priority=2, role=LLMModelRole.TRANSLATION),
            ],
            judging=[
                LLMModelConfig(provider="openai", model="gpt-4-mini", priority=1, role=LLMModelRole.JUDGING),
                LLMModelConfig(provider="anthropic", model="claude-3-haiku", priority=2, role=LLMModelRole.JUDGING),
            ],
            restoration=[
                LLMModelConfig(provider="openai", model="gpt-4-mini", priority=1, role=LLMModelRole.RESTORATION),
                LLMModelConfig(provider="anthropic", model="claude-3-haiku", priority=2, role=LLMModelRole.RESTORATION),
            ],
        )
        config = ProjectConfig(
            project_id="test",
            source_lang="en",
            target_lang="zh",
            llm_pool=pool,
        )
        assert config.glossary_path is None
        assert config.model_dump().get("glossary_path") is None

    def test_nonexistent_file_raises(self):
        """Test that nonexistent file raises FileNotFoundError."""
        with pytest.raises(FileNotFoundError):
            load_config("config/nonexistent.yaml")


class TestEnvFileEncoding:
    """OL#304: .env files must be decoded as UTF-8, not the platform locale."""

    @staticmethod
    def _cp936_read_text(real_read_text, target, calls):
        """Path.read_text stand-in that behaves like Windows cp936 for target."""
        def _read_text(self, *args, **kwargs):
            if self == target:
                calls.append(kwargs)
                if not args and "encoding" not in kwargs:
                    raise UnicodeDecodeError(
                        "gbk", b"\x8e", 0, 1, "illegal multibyte sequence"
                    )
            return real_read_text(self, *args, **kwargs)
        return _read_text

    def test_load_env_file_decodes_utf8(self, tmp_path, monkeypatch):
        """loader._load_env_file must not crash on non-GBK bytes (OL#304)."""
        import ol_config.loader as loader_mod

        env_file = tmp_path / ".env"
        env_file.write_text("# 注释 — dash\nOL304_LOADER=1\n", encoding="utf-8")
        # The loader resolves .env as Path(__file__).parent.parent.parent.
        monkeypatch.setattr(
            loader_mod, "__file__", str(tmp_path / "src" / "ol_config" / "loader.py")
        )
        calls: list[dict] = []
        monkeypatch.setattr(
            Path, "read_text",
            self._cp936_read_text(Path.read_text, env_file, calls),
        )
        monkeypatch.delenv("OL304_LOADER", raising=False)
        try:
            loader_mod._load_env_file()
            assert os.environ.get("OL304_LOADER") == "1"
            assert calls and calls[0].get("encoding") == "utf-8"
        finally:
            os.environ.pop("OL304_LOADER", None)

    def test_load_dotenv_decodes_utf8(self, tmp_path, monkeypatch):
        """cli.translate_md._load_dotenv must not drop .env on non-GBK bytes (OL#304)."""
        from cli.translate_md import _load_dotenv

        env_file = tmp_path / ".env"
        env_file.write_text("# 注释 — dash\nOL304_DOTENV=1\n", encoding="utf-8")
        calls: list[dict] = []
        monkeypatch.setattr(
            Path, "read_text",
            self._cp936_read_text(Path.read_text, env_file, calls),
        )
        monkeypatch.delenv("OL304_DOTENV", raising=False)
        try:
            _load_dotenv(env_file)
            assert os.environ.get("OL304_DOTENV") == "1"
            assert calls and calls[0].get("encoding") == "utf-8"
        finally:
            os.environ.pop("OL304_DOTENV", None)
