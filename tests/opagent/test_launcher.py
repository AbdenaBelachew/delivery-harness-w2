"""One-command launcher: .env parsing, precedence, secrecy, and a real --check run against SQLite."""
import os
import subprocess
import sys
from pathlib import Path

from operator_agent.launcher import apply_env, load_env_file, main, summary

ROOT = Path(__file__).resolve().parents[2]


def test_only_operator_keys_are_read_and_week2_keys_are_ignored(tmp_path):
    f = tmp_path / ".env"
    f.write_text("SIMHOURS_MODEL_API_KEY=sk-should-not-be-read\nHARNESS_REGISTRATION_SECRET=x\nOPERATOR_PG_HOST=db\nOPERATOR_MODE=simulation\n", encoding="utf-8")
    assert load_env_file(f) == {"OPERATOR_PG_HOST": "db", "OPERATOR_MODE": "simulation"}


def test_parsing_handles_comments_quotes_crlf_and_hash_inside_passwords(tmp_path):
    f = tmp_path / ".env"
    f.write_bytes(b'# comment\r\n  # indented comment\r\nOPERATOR_PG_PASSWORD=p@ss#w0rd/x\r\nOPERATOR_PG_USER="quoted user"\r\nOPERATOR_PG_PORT=\'5433\'\r\nnot a setting\r\nOPERATOR_EMPTY=\r\n')
    v = load_env_file(f)
    assert v["OPERATOR_PG_PASSWORD"] == "p@ss#w0rd/x" and v["OPERATOR_PG_USER"] == "quoted user" and v["OPERATOR_PG_PORT"] == "5433" and v["OPERATOR_EMPTY"] == ""


def test_missing_file_is_not_an_error(tmp_path):
    assert load_env_file(tmp_path / "nope.env") == {}


def test_real_environment_wins_over_the_file():
    env = {"OPERATOR_PG_HOST": "from-real-env"}
    used = apply_env({"OPERATOR_PG_HOST": "from-file", "OPERATOR_PG_USER": "u"}, env)
    assert env == {"OPERATOR_PG_HOST": "from-real-env", "OPERATOR_PG_USER": "u"} and used == ["OPERATOR_PG_USER"]


def test_summary_never_contains_the_password_or_token(monkeypatch):
    for k, v in {"OPERATOR_PG_HOST": "h", "OPERATOR_PG_PASSWORD": "hunter2-secret", "OPERATOR_ADMIN_TOKEN": "tok-secret-value", "OPERATOR_PG_DBNAME": "d"}.items():
        monkeypatch.setenv(k, v)
    text = "\n".join(summary())
    assert "hunter2" not in text and "tok-secret" not in text and "enabled" in text and "PostgreSQL h:5432 / d" in text


def test_admin_api_reported_disabled_without_token(monkeypatch):
    monkeypatch.delenv("OPERATOR_ADMIN_TOKEN", raising=False)
    assert any("DISABLED" in l for l in summary())


def test_check_mode_runs_the_real_startup_checks_on_sqlite_and_prints_no_secrets(tmp_path):
    env = tmp_path / ".env"
    env.write_text(f"OPERATOR_DB={tmp_path / 'op.db'}\nOPERATOR_ADMIN_TOKEN=very-secret-token-value\nOPERATOR_MODEL_PROVIDER=scripted\n", encoding="utf-8")
    clean = {k: v for k, v in os.environ.items() if not k.startswith("OPERATOR_")}
    r = subprocess.run([sys.executable, str(ROOT / "scripts" / "run_operator.py"), "--check", "--env-file", str(env)], capture_output=True, text=True, env=clean, cwd=tmp_path, timeout=120)
    assert r.returncode == 0, r.stderr
    assert "'backend': 'sqlite'" in r.stdout and "'migrations': 6" in r.stdout and "'agents': 6" in r.stdout
    assert "very-secret-token-value" not in r.stdout + r.stderr


def test_a_failing_start_reports_one_clean_line_and_exit_code_1(tmp_path, capsys, monkeypatch):
    for k in [k for k in os.environ if k.startswith("OPERATOR_")]:
        monkeypatch.delenv(k)
    env = tmp_path / ".env"
    env.write_text("OPERATOR_MODEL_PROVIDER=scripted\nOPERATOR_PG_HOST=127.0.0.1\nOPERATOR_PG_PORT=1\nOPERATOR_PG_PASSWORD=never-print-this\n", encoding="utf-8")
    monkeypatch.setattr("operator_agent.launcher.os.environ", dict(os.environ))
    code = main(["--check", "--env-file", str(env)])
    cap = capsys.readouterr()
    assert code == 1 and "could not start" in cap.err and "never-print-this" not in cap.out + cap.err
