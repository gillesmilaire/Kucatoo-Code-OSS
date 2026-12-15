"""Public OSS provider-credential exchange and CLI safety tests."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from model_harness.core import credential_exchange, provider_keys, user_keys
from model_harness.core.config import (
    PROVIDER_BASE_URLS,
    QWEN_4_MAX,
    QWEN_FLASH,
    ProviderConfig,
)

ROOT = Path(__file__).resolve().parents[1]
PASSPHRASE = "correct horse battery"


def _load_cli():
    spec = importlib.util.spec_from_file_location(
        "kucatoo_provider_credentials_cli", ROOT / "app.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


cli = _load_cli()
runner = CliRunner()


@pytest.fixture(autouse=True)
def isolated_provider_env(monkeypatch):
    for names in provider_keys.PROVIDER_KEY_ENV.values():
        for name in names:
            monkeypatch.delenv(name, raising=False)
    for name in provider_keys.PROVIDER_BASE_URL_ENV.values():
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv("KUCATOO_CREDENTIAL_PASSPHRASE", raising=False)
    monkeypatch.setattr(cli, "_PARENT_ENV", {})
    user_keys.clear_user_key_overrides()
    yield
    user_keys.clear_user_key_overrides()


def _package(items):
    return credential_exchange.encrypt_package(
        "provider_keys", items, PASSPHRASE)


def _export(env_path, output_path, *, force=False):
    args = [
        "export-credentials", "--env-file", str(env_path),
        "--output", str(output_path),
    ]
    if force:
        args.append("--force")
    return runner.invoke(
        cli.app, args, input=f"{PASSPHRASE}\n{PASSPHRASE}\n")


def _import(env_path, input_path, *, mode="merge"):
    return runner.invoke(cli.app, [
        "import-credentials", "--env-file", str(env_path),
        "--input", str(input_path), "--mode", mode,
    ], input=f"{PASSPHRASE}\n")


def test_crypto_schema_roundtrip_and_no_plaintext():
    items = [{"provider": "kimi", "api_key": "sk-test-secret", "base_url": None}]
    package = _package(items)
    assert package["schema"] == "kucatoo.credentials.v1"
    assert package["kind"] == "provider_keys"
    assert package["cipher"] == "AES-256-GCM"
    assert package["kdf"]["name"] == "PBKDF2-HMAC-SHA256"
    assert package["kdf"]["iterations"] == 600_000
    assert "sk-test-secret" not in json.dumps(package)
    assert credential_exchange.decrypt_package(
        package, PASSPHRASE, "provider_keys") == items


def test_export_uses_process_precedence_aliases_and_distinct_qwen_slots(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text(
        "KIMI_API_KEY=sk-file-kimi\n"
        "MOONSHOT_API_KEY=sk-file-moonshot\n"
        "BAILIAN_CODING_PLAN_API_KEY=sk-file-qwen\n"
        "DASHSCOPE_API_KEY=sk-file-dashscope\n"
        "KIMI_BASE_URL=https://file.example.com/v1\n",
        encoding="utf-8")
    monkeypatch.setenv("MOONSHOT_API_KEY", "sk-process-moonshot")
    monkeypatch.setenv("BAILIAN_CODING_PLAN_API_KEY", "sk-process-qwen")
    monkeypatch.setenv("DASHSCOPE_API_KEY", "sk-process-dashscope")
    monkeypatch.setenv("KIMI_BASE_URL", "https://process.example.com/v1/")

    items = {
        item["provider"]: item
        for item in credential_exchange.provider_env_payload(env)
    }
    assert set(items) == {"kimi", "qwen", "dashscope"}
    assert items["kimi"]["api_key"] == "sk-process-moonshot"
    assert items["kimi"]["base_url"] == "https://process.example.com/v1"
    assert items["qwen"]["api_key"] == "sk-process-qwen"
    assert items["dashscope"]["api_key"] == "sk-process-dashscope"


def test_every_provider_exports_its_default_base_url(tmp_path, monkeypatch):
    for slot, names in provider_keys.PROVIDER_KEY_ENV.items():
        monkeypatch.setenv(names[0], f"test-only-{slot}")
    items = credential_exchange.provider_env_payload(tmp_path / ".env")

    assert len(items) == len(provider_keys.PROVIDER_KEY_ENV)
    for item in items:
        assert item["base_url"] == PROVIDER_BASE_URLS[item["provider"]]
        assert item["base_url"].startswith("https://")


def test_cli_export_roundtrip_and_overwrite_protection(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    output = tmp_path / "credentials.json"
    env.write_text(
        "DEEPSEEK_API_KEY=sk-file-deepseek\n"
        "DEEPSEEK_BASE_URL=https://file.example.com/v1\n",
        encoding="utf-8")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-process-deepseek")

    result = _export(env, output)
    assert result.exit_code == 0, result.output
    assert "sk-process-deepseek" not in result.output
    package_text = output.read_text(encoding="utf-8")
    assert "sk-process-deepseek" not in package_text
    package = json.loads(package_text)
    items = credential_exchange.decrypt_package(
        package, PASSPHRASE, "provider_keys")
    assert items == [{
        "provider": "deepseek", "api_key": "sk-process-deepseek",
        "base_url": "https://file.example.com/v1",
    }]

    original = output.read_bytes()
    refused = _export(env, output)
    assert refused.exit_code != 0
    assert "--force" in refused.output
    assert output.read_bytes() == original
    forced = _export(env, output, force=True)
    assert forced.exit_code == 0, forced.output
    assert output.read_bytes() != original
    assert list(tmp_path.glob(".credential-export-*")) == []


def test_wrong_passphrase_and_tampering_never_mutate_destination(tmp_path):
    env = tmp_path / ".env"
    original = b"DEEPSEEK_API_KEY=sk-original\nWORKSPACE_DIR=F:/work\n"
    env.write_bytes(original)
    package = _package([{"provider": "kimi", "api_key": "sk-new"}])

    with pytest.raises(credential_exchange.CredentialExchangeError):
        credential_exchange.import_provider_credentials(
            package, env, "wrong passphrase")
    assert env.read_bytes() == original

    package["payload"] = ("A" if package["payload"][0] != "A" else "B") + package["payload"][1:]
    with pytest.raises(credential_exchange.CredentialExchangeError):
        credential_exchange.import_provider_credentials(
            package, env, PASSPHRASE)
    assert env.read_bytes() == original
    assert not (tmp_path / "backups" / "credential-imports").exists()


def test_cli_merge_preserves_unlisted_and_unrelated_settings_with_encrypted_backup(
        tmp_path, monkeypatch):
    env = tmp_path / ".env"
    source = tmp_path / "source.json"
    env.write_text(
        "MOONSHOT_API_KEY=sk-old-moonshot\n"
        "DEEPSEEK_API_KEY=sk-keep-deepseek\n"
        "QWEN_BASE_URL=https://old-qwen.example.com/v1\n"
        "WORKSPACE_DIR=F:/workspaces/current\n"
        "UNRELATED_SETTING=keep-me\n",
        encoding="utf-8")
    monkeypatch.setenv("MOONSHOT_API_KEY", "sk-old-moonshot")
    source.write_text(json.dumps(_package([
        {"provider": "kimi", "api_key": "sk-new-kimi",
         "base_url": "https://new-kimi.example.com/v1"},
        {"provider": "qwen", "api_key": "sk-new-qwen", "base_url": None},
    ])), encoding="utf-8")

    result = _import(env, source)
    assert result.exit_code == 0, result.output
    assert "sk-new-kimi" not in result.output
    values = credential_exchange.dotenv_values(env)
    assert values["KIMI_API_KEY"] == "sk-new-kimi"
    assert values["KIMI_BASE_URL"] == "https://new-kimi.example.com/v1"
    assert values["BAILIAN_CODING_PLAN_API_KEY"] == "sk-new-qwen"
    assert values["DEEPSEEK_API_KEY"] == "sk-keep-deepseek"
    assert values["WORKSPACE_DIR"] == "F:/workspaces/current"
    assert values["UNRELATED_SETTING"] == "keep-me"
    assert "MOONSHOT_API_KEY" not in values
    # A legacy null base URL inherits the provider's effective default.
    assert values["QWEN_BASE_URL"] == PROVIDER_BASE_URLS["qwen"]
    assert credential_exchange.os.environ["KIMI_API_KEY"] == "sk-new-kimi"
    assert "MOONSHOT_API_KEY" not in credential_exchange.os.environ

    backups = list((tmp_path / "backups" / "credential-imports").glob("*.json"))
    assert len(backups) == 1
    backup_text = backups[0].read_text(encoding="utf-8")
    assert "sk-old-moonshot" not in backup_text
    previous = credential_exchange.decrypt_package(
        json.loads(backup_text), PASSPHRASE, "pre_import_backup")
    assert previous["MOONSHOT_API_KEY"] == "sk-old-moonshot"
    assert previous["UNRELATED_SETTING"] == "keep-me"


def test_replace_removes_omitted_managed_values_but_not_unrelated_settings(
        tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text(
        "KIMI_API_KEY=sk-old-kimi\n"
        "DEEPSEEK_API_KEY=sk-old-deepseek\n"
        "DEEPSEEK_BASE_URL=https://old.example.com/v1\n"
        "WORKSPACE_DIR=F:/workspaces/current\n",
        encoding="utf-8")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-old-deepseek")
    monkeypatch.setenv("KIMI_BASE_URL", "https://old-kimi.example.com/v1")

    result = credential_exchange.import_provider_credentials(
        _package([{
            "provider": "tavily", "api_key": "tvly-new",
            "base_url": "https://search.example.com",
        }]), env, PASSPHRASE, mode="replace")
    values = credential_exchange.dotenv_values(env)
    assert values["TAVILY_API_KEY"] == "tvly-new"
    assert values["TAVILY_BASE_URL"] == "https://search.example.com"
    assert values["WORKSPACE_DIR"] == "F:/workspaces/current"
    for name in ("KIMI_API_KEY", "DEEPSEEK_API_KEY", "DEEPSEEK_BASE_URL"):
        assert name not in values
    assert "DEEPSEEK_API_KEY" not in credential_exchange.os.environ
    assert "KIMI_BASE_URL" not in credential_exchange.os.environ
    assert result["mode"] == "replace"


def test_write_failure_preserves_destination_and_process(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    original = b"DEEPSEEK_API_KEY=sk-original\nUNRELATED_SETTING=keep\n"
    env.write_bytes(original)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-original")

    def fail_replace(_source, _destination):
        raise OSError("simulated write failure")

    monkeypatch.setattr(credential_exchange.os, "replace", fail_replace)
    with pytest.raises(OSError):
        credential_exchange.import_provider_credentials(
            _package([{"provider": "deepseek", "api_key": "sk-new"}]),
            env, PASSPHRASE)
    assert env.read_bytes() == original
    assert credential_exchange.os.environ["DEEPSEEK_API_KEY"] == "sk-original"
    backup = next((tmp_path / "backups" / "credential-imports").glob("*.json"))
    assert "sk-original" not in backup.read_text(encoding="utf-8")


def test_default_base_env_byok_precedence_and_custom_code_bases(monkeypatch):
    assert set(provider_keys.PROVIDER_BASE_URL_ENV) == set(provider_keys.PROVIDER_KEY_ENV)
    for slot, env_name in provider_keys.PROVIDER_BASE_URL_ENV.items():
        if slot not in PROVIDER_BASE_URLS:
            continue
        custom = f"https://{slot}.example.com/v1/"
        monkeypatch.setenv(env_name, custom)
        config = ProviderConfig(
            model_id=f"test-{slot}", provider=slot,
            api_base=PROVIDER_BASE_URLS[slot])
        assert config.get_api_base() == custom.rstrip("/")

    monkeypatch.setenv("QWEN_BASE_URL", "https://qwen-env.example.com/v1")
    assert QWEN_4_MAX.get_api_base() == QWEN_4_MAX.api_base
    monkeypatch.setenv("DASHSCOPE_BASE_URL", "https://dash-env.example.com/v1")
    assert QWEN_FLASH.get_api_base() == "https://dash-env.example.com/v1"

    custom_code = ProviderConfig(
        model_id="custom", provider="deepseek",
        api_base="https://code-custom.example.com/v1")
    assert custom_code.get_api_base() == "https://code-custom.example.com/v1"
    with user_keys.scoped_user_key_override(
            "deepseek", {"api_key": "sk-byok", "base_url": "https://byok.example.com/v1"}):
        assert custom_code.get_api_base() == "https://byok.example.com/v1"


def test_override_warnings_report_only_parent_variable_names(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    source = tmp_path / "source.json"
    env.write_text("KIMI_API_KEY=sk-file-old\n", encoding="utf-8")
    source.write_text(json.dumps(_package([
        {"provider": "kimi", "api_key": "sk-new-secret"},
    ])), encoding="utf-8")
    monkeypatch.setenv("KIMI_API_KEY", "sk-parent-secret")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-unrelated-parent")
    monkeypatch.setattr(cli, "_PARENT_ENV", {
        "KIMI_API_KEY": "sk-parent-secret",
        "DEEPSEEK_API_KEY": "sk-unrelated-parent",
    })

    result = _import(env, source)
    assert result.exit_code == 0, result.output
    assert "KIMI_API_KEY" in result.output
    assert "DEEPSEEK_API_KEY" not in result.output
    assert "sk-parent-secret" not in result.output
    assert "sk-unrelated-parent" not in result.output
    assert "sk-new-secret" not in result.output
    assert "parent shell environment is unchanged" in result.output


def test_credential_cli_help_has_safe_options_and_no_passphrase_argument():
    for command, path_option in (
            ("export-credentials", "--output"), ("export", "--output"),
            ("import-credentials", "--input"), ("import", "--input")):
        result = runner.invoke(cli.app, [command, "--help"])
        assert result.exit_code == 0
        assert "--env-file" in result.output
        assert path_option in result.output
        assert "--plain" in result.output
        assert "--passphrase" not in result.output
    assert "--force" in runner.invoke(
        cli.app, ["export-credentials", "--help"]).output
    imported_help = runner.invoke(cli.app, ["import-credentials", "--help"]).output
    assert "--mode" in imported_help
    assert "merge" in imported_help and "replace" in imported_help


def test_session_passphrase_supports_unattended_export_without_stdin(
        tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text("DEEPSEEK_API_KEY=sk-automation-fake\n", encoding="utf-8")
    output = tmp_path / "credentials.json"
    monkeypatch.setenv("KUCATOO_CREDENTIAL_PASSPHRASE", PASSPHRASE)

    result = runner.invoke(cli.app, [
        "export-credentials", "--env-file", str(env), "--output", str(output)])

    assert result.exit_code == 0, result.output
    assert "Passphrase" not in result.output
    assert "sk-automation-fake" not in output.read_text(encoding="utf-8")


def test_doctor_reports_every_provider_slot_and_kimi_alias(monkeypatch):
    monkeypatch.setattr(cli, "_docker_ok", lambda: False)
    monkeypatch.setenv("MOONSHOT_API_KEY", "sk-alias-fake")
    monkeypatch.setenv("ZAI_API_KEY", "sk-zai-fake")
    monkeypatch.setenv("BAILIAN_CODING_PLAN_API_KEY", "sk-qwen-fake")
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-openrouter-fake")
    monkeypatch.setenv("TAVILY_API_KEY", "tvly-fake")

    result = runner.invoke(cli.app, ["doctor"])

    assert result.exit_code == 0
    for name in (
            "KIMI_API_KEY", "DEEPSEEK_API_KEY", "GLM_API_KEY",
            "BAILIAN_CODING_PLAN_API_KEY", "DASHSCOPE_API_KEY",
            "MINIMAX_API_KEY", "OPENROUTER_API_KEY", "TAVILY_API_KEY"):
        assert name in result.output
    for name in ("KIMI_API_KEY", "GLM_API_KEY", "BAILIAN_CODING_PLAN_API_KEY",
                 "OPENROUTER_API_KEY", "TAVILY_API_KEY"):
        line = next(line for line in result.output.splitlines() if name in line)
        assert "not set" not in line
    assert "sk-alias-fake" not in result.output and "sk-zai-fake" not in result.output
    assert cli._env_for_provider("qwen") == "BAILIAN_CODING_PLAN_API_KEY"
    assert cli._env_for_provider("openrouter") == "OPENROUTER_API_KEY"


def test_glm_zai_alias_exports_as_glm(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text("ZAI_API_KEY=sk-zai-export-fake\n", encoding="utf-8")
    monkeypatch.delenv("GLM_API_KEY", raising=False)

    items = credential_exchange.provider_env_payload(env)

    assert len(items) == 1
    assert items[0]["provider"] == "glm"
    assert items[0]["api_key"] == "sk-zai-export-fake"


def test_setup_credentials_defaults_to_openrouter_without_json(tmp_path):
    env = tmp_path / ".env"
    env.write_text("UNRELATED_SETTING=keep\n", encoding="utf-8")

    result = runner.invoke(
        cli.app, ["setup-credentials", "--env-file", str(env)],
        input=f"sk-openrouter-setup-fake\n{PASSPHRASE}\n")

    assert result.exit_code == 0, result.output
    values = credential_exchange.dotenv_values(env)
    assert values["OPENROUTER_API_KEY"] == "sk-openrouter-setup-fake"
    assert values["UNRELATED_SETTING"] == "keep"
    assert credential_exchange.os.environ["OPENROUTER_API_KEY"] == \
        "sk-openrouter-setup-fake"
    assert "sk-openrouter-setup-fake" not in result.output
    backup = next((tmp_path / "backups" / "credential-imports").glob("*.json"))
    assert "sk-openrouter-setup-fake" not in backup.read_text(encoding="utf-8")


def test_setup_credentials_accepts_zai_alias_and_custom_base(tmp_path):
    env = tmp_path / ".env"

    result = runner.invoke(cli.app, [
        "setup-credentials", "--provider", "zai", "--env-file", str(env),
        "--base-url", "https://zai-custom.example.com/v1",
    ], input=f"sk-zai-setup-fake\n{PASSPHRASE}\n")

    assert result.exit_code == 0, result.output
    values = credential_exchange.dotenv_values(env)
    assert values["GLM_API_KEY"] == "sk-zai-setup-fake"
    assert values["GLM_BASE_URL"] == "https://zai-custom.example.com/v1"
    assert "sk-zai-setup-fake" not in result.output


def test_setup_credentials_rejects_unknown_provider_without_writing(tmp_path):
    env = tmp_path / ".env"
    result = runner.invoke(cli.app, [
        "setup-credentials", "--provider", "unknown", "--env-file", str(env)])

    assert result.exit_code != 0
    assert not env.exists()
    assert "--provider" in runner.invoke(
        cli.app, ["setup-credentials", "--help"]).output


def test_plain_export_and_import_aliases_round_trip_without_terminal_secrets(tmp_path):
    env = tmp_path / "source.env"
    env.write_text(
        "DEEPSEEK_API_KEY=sk-plain-roundtrip\n"
        "DEEPSEEK_BASE_URL=https://custom.example.com/v1\n",
        encoding="utf-8")
    package_path = tmp_path / "provider-plain.json"

    exported = runner.invoke(cli.app, [
        "export", "--plain", "--env-file", str(env),
        "--output", str(package_path),
    ])
    assert exported.exit_code == 0, exported.output
    assert "UNENCRYPTED" in exported.output
    assert "deepseek base_url: https://custom.example.com/v1" in exported.output
    assert "sk-plain-roundtrip" not in exported.output
    package_text = package_path.read_text(encoding="utf-8")
    assert "sk-plain-roundtrip" in package_text
    package = json.loads(package_text)
    assert package["schema"] == credential_exchange.PLAIN_SCHEMA
    assert package["encryption"] == "none"
    assert credential_exchange.validate_plain_provider_package(package) == [{
        "provider": "deepseek", "api_key": "sk-plain-roundtrip",
        "base_url": "https://custom.example.com/v1",
    }]

    destination = tmp_path / "destination.env"
    imported = runner.invoke(cli.app, [
        "import", "--plain", "--env-file", str(destination),
        "--input", str(package_path),
    ], input=f"{PASSPHRASE}\n")
    assert imported.exit_code == 0, imported.output
    assert "deepseek base_url: https://custom.example.com/v1" in imported.output
    assert "sk-plain-roundtrip" not in imported.output
    values = credential_exchange.dotenv_values(destination)
    assert values["DEEPSEEK_API_KEY"] == "sk-plain-roundtrip"
    assert values["DEEPSEEK_BASE_URL"] == "https://custom.example.com/v1"
    backup = next((tmp_path / "backups" / "credential-imports").glob("*.json"))
    assert "sk-plain-roundtrip" not in backup.read_text(encoding="utf-8")


def test_plain_import_rejects_encrypted_package_without_mutation(tmp_path):
    env = tmp_path / "destination.env"
    env.write_text("UNRELATED_SETTING=keep\n", encoding="utf-8")
    package_path = tmp_path / "encrypted.json"
    package_path.write_text(json.dumps(_package([
        {"provider": "kimi", "api_key": "sk-not-imported"},
    ])), encoding="utf-8")

    result = runner.invoke(cli.app, [
        "import", "--plain", "--env-file", str(env),
        "--input", str(package_path),
    ], input=f"{PASSPHRASE}\n")

    assert result.exit_code != 0
    assert "plaintext credential package" in result.output
    assert credential_exchange.dotenv_values(env) == {"UNRELATED_SETTING": "keep"}
    assert "sk-not-imported" not in result.output
