#!/usr/bin/env python3
from __future__ import annotations

import http.server
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
SYNTHETIC_KEY = "synthetic-ai-1197-proof"
ENV_KEY = "OpenAI_Api_Key"
RELEASE_COMMIT = "f81a09ec6fc064dbdd8e3fd0da4f95efd0578857"


class ProofHandler(http.server.BaseHTTPRequestHandler):
    requests: list[tuple[str, bool]] = []

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        self.rfile.read(length)
        self.requests.append((self.path, self.headers.get("Authorization") == f"Bearer {SYNTHETIC_KEY}"))
        body = b'{"error":{"message":"intentional disposable proof response"}}'
        self.send_response(500)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, _format: str, *_args: object) -> None:
        return


def run(
    command: list[str],
    cwd: Path,
    env: dict[str, str],
    *,
    input_text: str | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        command,
        cwd=cwd,
        env=env,
        text=True,
        input=input_text,
        capture_output=True,
        check=False,
    )


def require(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def main() -> None:
    require(os.name == "nt", "native Windows is required")
    codex = shutil.which("codex")
    require(codex is not None, "codex executable is unavailable")
    version = run([codex, "--version"], ROOT, os.environ.copy())
    require(version.returncode == 0 and "0.164.0" in version.stdout, "unexpected Codex version")

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), ProofHandler)
    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()
    port = server.server_address[1]

    requirements_path = Path(os.environ["ProgramData"]) / "OpenAI" / "Codex" / "requirements.toml"
    require(not requirements_path.exists(), "hosted runner already has managed requirements")
    requirements_path.parent.mkdir(parents=True, exist_ok=True)
    requirements_path.write_text(
        "\n".join(
            [
                'allowed_login_methods = ["chatgpt"]',
                'model_provider = "gateway"',
                'allowed_model_providers = ["gateway"]',
                "",
                "[model_providers.gateway]",
                'name = "AI-1197 disposable gateway"',
                f'base_url = "http://127.0.0.1:{port}/v1"',
                f'env_key = "{ENV_KEY}"',
                'wire_api = "responses"',
                "requires_openai_auth = true",
                "request_max_retries = 0",
                "stream_max_retries = 0",
                "",
            ]
        ),
        encoding="utf-8",
    )

    with tempfile.TemporaryDirectory(prefix="ai-1197-proof-") as scratch_text:
        scratch = Path(scratch_text)
        codex_home = scratch / "empty-codex-home"
        codex_home.mkdir()
        repo = scratch / "repo"
        repo.mkdir()
        env = os.environ.copy()
        env["CODEX_HOME"] = str(codex_home)
        env["OPENAI_API_KEY"] = SYNTHETIC_KEY
        env["DISABLE_TELEMETRY"] = "1"

        for command in (
            ["git", "init", "-b", "main"],
            ["git", "config", "user.name", "AI-1197 Proof"],
            ["git", "config", "user.email", "proof@invalid.example"],
        ):
            result = run(command, repo, env)
            require(result.returncode == 0, f"scratch Git setup failed: {command[1]}")
        (repo / "proof.txt").write_text("before\n", encoding="utf-8")
        require(run(["git", "add", "proof.txt"], repo, env).returncode == 0, "Git add failed")
        require(run(["git", "commit", "-m", "before"], repo, env).returncode == 0, "first commit failed")
        (repo / "proof.txt").write_text("after\n", encoding="utf-8")
        require(run(["git", "add", "proof.txt"], repo, env).returncode == 0, "second Git add failed")
        require(run(["git", "commit", "-m", "after"], repo, env).returncode == 0, "second commit failed")

        login = run([codex, "login", "status"], repo, env)
        login_lines = [line.strip() for line in (login.stdout + "\n" + login.stderr).splitlines() if line.strip()]
        require(login.returncode == 1 and login_lines == ["Not logged in"], "account storage was not empty")
        startup = run([codex, "app-server", "--print-startup-config"], repo, env)
        require(startup.returncode == 0, "Codex startup policy probe failed")
        payload = json.loads(startup.stdout)
        requirements = payload["configRequirements"]["requirements"]
        provider = requirements["modelProviders"]["gateway"]
        require(requirements["modelProvider"] == "gateway", "managed provider was not selected")
        require(provider["env_key"] == ENV_KEY, "mixed-case provider variable changed")
        require(provider["requires_openai_auth"] is True, "account-auth requirement was not preserved")

        helper = ROOT / "skills" / "autoreview" / "scripts" / "autoreview"
        helper_command = [
            sys.executable,
            str(helper),
            "--mode",
            "branch",
            "--base",
            "HEAD~1",
            "--codex-bin",
            codex,
            "--model",
            "proof-model",
            "--codex-no-fallback",
            "--engine-timeout-seconds",
            "20",
            "--no-web-search",
        ]
        helper_result = run(helper_command, repo, env)
        require(ProofHandler.requests, "shipped helper never reached the disposable provider")
        require(all(valid for _path, valid in ProofHandler.requests), "provider request did not use the synthetic key")
        require(
            "login status reported no login" not in helper_result.stderr.lower(),
            "shipped helper stopped on empty account storage",
        )

        missing_env = env.copy()
        missing_env.pop("OPENAI_API_KEY", None)
        received_before_missing = len(ProofHandler.requests)
        missing = run(helper_command, repo, missing_env)
        missing_text = "\n".join((missing.stdout, missing.stderr))
        missing_line = next((line.strip() for line in missing_text.splitlines() if ENV_KEY.lower() in line.lower()), "")
        require(missing.returncode != 0 and missing_line, "helper missing-provider-variable diagnostic was absent")
        require(
            len(ProofHandler.requests) == received_before_missing,
            "missing-provider-variable helper reached the endpoint",
        )
        require(
            "login status reported no login" not in missing_text.lower(),
            "helper replaced the provider diagnostic with subscription advice",
        )
        require(SYNTHETIC_KEY not in missing_text, "synthetic key appeared in diagnostics")

        requirements_path.unlink()
        system_config_path = Path(os.environ["ProgramData"]) / "OpenAI" / "Codex" / "config.toml"
        require(not system_config_path.exists(), "hosted runner already has system Codex config")
        system_config_path.write_text(
            "\n".join(
                [
                    'model_provider = "gateway"',
                    "",
                    "[features]",
                    "secret_auth_storage = false",
                    "",
                    "[model_providers.gateway]",
                    'name = "AI-1197 keyring gateway"',
                    f'base_url = "http://127.0.0.1:{port}/v1"',
                    'wire_api = "responses"',
                    "requires_openai_auth = true",
                    "request_max_retries = 0",
                    "stream_max_retries = 0",
                    "",
                ]
            ),
            encoding="utf-8",
        )
        keyring_home = scratch / "keyring-codex-home"
        keyring_home.mkdir()
        keyring_config = keyring_home / "config.toml"
        keyring_config.write_text(
            'cli_auth_credentials_store = "keyring"\n',
            encoding="utf-8",
        )
        keyring_env = env.copy()
        keyring_env["CODEX_HOME"] = str(keyring_home)
        keyring_env.pop("OPENAI_API_KEY", None)
        decoy_program_data = scratch / "decoy-program-data"
        decoy_program_data.mkdir()
        keyring_env["ProgramData"] = str(decoy_program_data)
        seeded = run(
            [codex, "login", "--with-api-key"],
            repo,
            keyring_env,
            input_text=SYNTHETIC_KEY,
        )
        require(seeded.returncode == 0, "direct keyring login could not be seeded")
        direct_status = run([codex, "login", "status"], repo, keyring_env)
        require(direct_status.returncode == 0, "direct keyring login was unavailable")
        encrypted_status = run(
            [codex, "-c", "features.secret_auth_storage=true", "login", "status"],
            repo,
            keyring_env,
        )
        encrypted_lines = [
            line.strip()
            for line in (encrypted_status.stdout + "\n" + encrypted_status.stderr).splitlines()
            if line.strip()
        ]
        require(
            encrypted_status.returncode == 1 and encrypted_lines == ["Not logged in"],
            "encrypted keyring was not empty",
        )
        direct_lines = [
            line.strip()
            for line in (direct_status.stdout + "\n" + direct_status.stderr).splitlines()
            if line.strip()
        ]
        require(direct_lines != ["Not logged in"], "direct keyring account was not selected")

        release_source = run(
            [
                "git",
                "show",
                f"{RELEASE_COMMIT}:skills/autoreview/scripts/autoreview",
            ],
            ROOT,
            keyring_env,
        )
        require(release_source.returncode == 0, "v0.12.0 helper was unavailable")
        release_helper = scratch / "autoreview-v0.12.0"
        release_helper.write_text(release_source.stdout, encoding="utf-8")

        def account_review(
            helper_path: Path,
            status_path: Path,
            review_env: dict[str, str],
            scenario: str,
        ) -> tuple[dict[str, object], subprocess.CompletedProcess[str]]:
            result = run(
                [
                    sys.executable,
                    str(helper_path),
                    "--mode",
                    "branch",
                    "--base",
                    "HEAD~1",
                    "--codex-bin",
                    codex,
                    "--model",
                    "proof-model",
                    "--codex-no-fallback",
                    "--engine-timeout-seconds",
                    "20",
                    "--status-output",
                    str(status_path),
                    "--no-web-search",
                ],
                repo,
                review_env,
            )
            require(result.returncode != 0, f"disposable {scenario} review unexpectedly succeeded")
            if not status_path.is_file():
                diagnostic = result.stderr[-4000:]
                require(SYNTHETIC_KEY not in diagnostic, f"synthetic key appeared in {scenario} diagnostic")
                print("missing_status_stderr=" + diagnostic.replace(str(scratch), "<scratch>"))
            require(status_path.is_file(), f"{scenario} review status was absent")
            status = json.loads(status_path.read_text(encoding="utf-8"))
            require(isinstance(status, dict), f"{scenario} review status was invalid")
            require(status.get("reviewer_exit_code") is not None, f"{scenario} reviewer did not launch")
            return status, result

        requests_before_keyring = len(ProofHandler.requests)
        release_status, release_result = account_review(
            release_helper,
            scratch / "release-keyring-status.json",
            keyring_env,
            "keyring",
        )
        candidate_status, candidate_result = account_review(
            helper,
            scratch / "candidate-keyring-status.json",
            keyring_env,
            "keyring",
        )
        print("release_keyring_status=" + json.dumps(release_status, sort_keys=True))
        print("candidate_keyring_status=" + json.dumps(candidate_status, sort_keys=True))
        for label, result in (("release", release_result), ("candidate", candidate_result)):
            diagnostic = result.stderr[-4000:]
            require(SYNTHETIC_KEY not in diagnostic, "synthetic key appeared in keyring diagnostic")
            print(f"{label}_keyring_stderr=" + diagnostic.replace(str(scratch), "<scratch>"))
        keyring_requests = ProofHandler.requests[requests_before_keyring:]
        require(len(keyring_requests) >= 2, "keyring reviews did not reach the endpoint")
        require(all(valid for _path, valid in keyring_requests), "keyring account changed")

        file_home = scratch / "file-codex-home"
        file_home.mkdir()
        file_env = env.copy()
        file_env["CODEX_HOME"] = str(file_home)
        file_env.pop("CODEX_API_KEY", None)
        file_env.pop("OPENAI_API_KEY", None)
        file_env["ProgramData"] = str(decoy_program_data)
        file_seeded = run(
            [codex, "-c", 'cli_auth_credentials_store="file"', "login", "--with-api-key"],
            repo,
            file_env,
            input_text=SYNTHETIC_KEY,
        )
        require(file_seeded.returncode == 0, "file account could not be seeded")
        require((file_home / "auth.json").is_file(), "file account was not written")
        system_config_path.write_text(
            "\n".join(
                [
                    'model_provider = "openai"',
                    'cli_auth_credentials_store = "keyring"',
                    "",
                    "[features]",
                    "secret_auth_storage = true",
                    "",
                    "[model_providers.openai]",
                    'name = "AI-1197 file provider"',
                    f'base_url = "http://127.0.0.1:{port}/v1"',
                    'wire_api = "responses"',
                    "requires_openai_auth = true",
                    "request_max_retries = 0",
                    "stream_max_retries = 0",
                    "",
                ]
            ),
            encoding="utf-8",
        )
        keyring_status = run([codex, "login", "status"], repo, file_env)
        keyring_lines = [
            line.strip()
            for line in (keyring_status.stdout + "\n" + keyring_status.stderr).splitlines()
            if line.strip()
        ]
        require(
            SYNTHETIC_KEY not in keyring_status.stdout + keyring_status.stderr,
            "synthetic key appeared in keyring status",
        )
        print(f"empty_keyring_exit={keyring_status.returncode}")
        print(f"empty_keyring_line_count={len(keyring_lines)}")
        print(f"empty_keyring_not_logged_in={'Not logged in' in keyring_lines}")
        require(
            keyring_status.returncode == 1 and "Not logged in" in keyring_lines,
            "system-selected keyring was not empty",
        )
        file_status = run(
            [codex, "-c", 'cli_auth_credentials_store="file"', "login", "status"],
            repo,
            file_env,
        )
        require(file_status.returncode == 0, "file account was unavailable")
        requests_before_file = len(ProofHandler.requests)
        release_file_status, release_file_result = account_review(
            release_helper,
            scratch / "release-file-status.json",
            file_env,
            "file-auth",
        )
        candidate_file_status, candidate_file_result = account_review(
            helper,
            scratch / "candidate-file-status.json",
            file_env,
            "file-auth",
        )
        for label, result in (
            ("release", release_file_result),
            ("candidate", candidate_file_result),
        ):
            diagnostic = result.stderr[-4000:]
            require(SYNTHETIC_KEY not in diagnostic, "synthetic key appeared in file-auth diagnostic")
            print(f"{label}_file_stderr=" + diagnostic.replace(str(scratch), "<scratch>"))
        file_requests = ProofHandler.requests[requests_before_file:]
        require(len(file_requests) >= 2, "file-auth reviews did not reach the endpoint")
        require(all(valid for _path, valid in file_requests), "file account changed")

        system_config_path.write_text(
            "\n".join(
                [
                    'model_provider = "gateway"',
                    "",
                    "[features]",
                    "secret_auth_storage = false",
                    "",
                    "[model_providers.gateway]",
                    'name = "AI-1197 system provider"',
                    f'base_url = "http://127.0.0.1:{port}/v1"',
                    f'env_key = "{ENV_KEY}"',
                    'wire_api = "responses"',
                    "requires_openai_auth = true",
                    "request_max_retries = 0",
                    "stream_max_retries = 0",
                    "",
                ]
            ),
            encoding="utf-8",
        )
        provider_home = scratch / "system-provider-codex-home"
        provider_home.mkdir()
        (provider_home / "config.toml").write_text(
            'cli_auth_credentials_store = "file"\n',
            encoding="utf-8",
        )
        provider_env = env.copy()
        provider_env["CODEX_HOME"] = str(provider_home)
        provider_env.pop("CODEX_API_KEY", None)
        provider_env["OPENAI_API_KEY"] = SYNTHETIC_KEY
        provider_env["ProgramData"] = str(decoy_program_data)
        provider_login = run([codex, "login", "status"], repo, provider_env)
        provider_login_lines = [
            line.strip()
            for line in (provider_login.stdout + "\n" + provider_login.stderr).splitlines()
            if line.strip()
        ]
        require(
            provider_login.returncode == 1 and provider_login_lines == ["Not logged in"],
            "system-provider account storage was not empty",
        )
        provider_status_path = scratch / "system-provider-status.json"
        requests_before_provider = len(ProofHandler.requests)
        provider_result = run(
            [*helper_command, "--status-output", str(provider_status_path)],
            repo,
            provider_env,
        )
        require(provider_result.returncode != 0, "disposable system-provider review unexpectedly succeeded")
        require(provider_status_path.is_file(), "system-provider review status was absent")
        provider_status = json.loads(provider_status_path.read_text(encoding="utf-8"))
        require(isinstance(provider_status, dict), "system-provider review status was invalid")
        require(provider_status.get("reviewer_exit_code") is not None, "system-provider reviewer did not launch")
        provider_requests = ProofHandler.requests[requests_before_provider:]
        require(provider_requests, "system provider did not reach the endpoint")
        require(all(valid for _path, valid in provider_requests), "system provider changed the synthetic key")
        provider_diagnostic = provider_result.stderr[-4000:]
        require(SYNTHETIC_KEY not in provider_diagnostic, "synthetic key appeared in provider diagnostic")

        print(f"windows={sys.getwindowsversion().major}.{sys.getwindowsversion().minor}.{sys.getwindowsversion().build}")
        print(f"codex={version.stdout.strip()}")
        print("empty_account_storage=true")
        print("managed_mixed_case_env_key=true")
        print("shipped_helper_endpoint_received=true")
        print("synthetic_authorization_valid=true")
        print(f"helper_exit_after_disposable_response={helper_result.returncode}")
        print(f"helper_missing_provider_variable={missing_line[:500]}")
        print(f"release_commit={RELEASE_COMMIT}")
        print(f"release_keyring_reviewer_exit={release_status['reviewer_exit_code']}")
        print(f"candidate_keyring_reviewer_exit={candidate_status['reviewer_exit_code']}")
        print("keyring_account_preserved=true")
        print("known_folder_ignores_program_data_environment=true")
        print(f"release_file_reviewer_exit={release_file_status['reviewer_exit_code']}")
        print(f"candidate_file_reviewer_exit={candidate_file_status['reviewer_exit_code']}")
        print("system_keyring_empty=true")
        print("file_account_preserved=true")
        print(f"system_provider_reviewer_exit={provider_status['reviewer_exit_code']}")
        print("system_provider_empty_account=true")
        print("system_provider_codex_api_key_unset=true")
        print("system_provider_endpoint_received=true")

    server.shutdown()
    server.server_close()


if __name__ == "__main__":
    main()
