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

import winreg


ROOT = Path(__file__).resolve().parent.parent
RELEASE_COMMIT = "f81a09ec6fc064dbdd8e3fd0da4f95efd0578857"
POLICY_KEY = r"SOFTWARE\Policies\OpenAI\Codex"
SYNTHETIC_KEYRING_KEY = "synthetic-ai-1197-registry-keyring"
SYNTHETIC_PROVIDER_KEY = "synthetic-ai-1197-registry-provider"
SYNTHETIC_FILE_KEY = "synthetic-ai-1197-registry-file"
SYNTHETIC_OTHER_KEYRING_KEY = "synthetic-ai-1197-registry-other-keyring"
PROVIDER_ENV_KEY = "OpenAI_Api_Key"


class ProofHandler(http.server.BaseHTTPRequestHandler):
    authorization_headers: list[str | None] = []
    exec_marker: Path | None = None
    requests_before_exec: list[bool] = []

    def record(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        self.rfile.read(length)
        self.authorization_headers.append(self.headers.get("Authorization"))
        if self.exec_marker is not None:
            self.requests_before_exec.append(not self.exec_marker.exists())
        body = b'{"error":{"message":"intentional disposable proof response"}}'
        self.send_response(500)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        self.record()

    def do_POST(self) -> None:
        self.record()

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


def trace_lines(path: Path) -> list[list[str]]:
    if not path.exists():
        return []
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
    ]


def main() -> None:
    require(os.name == "nt", "native Windows is required")
    codex = shutil.which("codex")
    require(codex is not None, "codex executable is unavailable")
    version = run([codex, "--version"], ROOT, os.environ.copy())
    require(
        version.returncode == 0 and "0.164.0" in version.stdout,
        "unexpected Codex version",
    )

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), ProofHandler)
    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()
    port = server.server_address[1]

    program_data = Path(os.environ["ProgramData"]) / "OpenAI" / "Codex"
    system_config = program_data / "config.toml"
    default_requirements = program_data / "requirements.toml"
    require(not system_config.exists(), "hosted runner already has system Codex config")
    require(
        not default_requirements.exists(),
        "hosted runner already has default managed requirements",
    )
    program_data.mkdir(parents=True, exist_ok=True)

    policy_key = winreg.CreateKeyEx(
        winreg.HKEY_LOCAL_MACHINE,
        POLICY_KEY,
        0,
        winreg.KEY_READ | winreg.KEY_SET_VALUE | winreg.KEY_WOW64_64KEY,
    )
    policy_written = False
    try:
        try:
            winreg.QueryValueEx(policy_key, "RequirementsPath")
        except FileNotFoundError:
            pass
        else:
            raise RuntimeError("hosted runner already has a RequirementsPath policy")

        with tempfile.TemporaryDirectory(prefix="ai-1197-registry-proof-") as scratch_text:
            scratch = Path(scratch_text)
            requirements_path = scratch / "managed" / "requirements.toml"
            requirements_path.parent.mkdir()
            winreg.SetValueEx(
                policy_key,
                "RequirementsPath",
                0,
                winreg.REG_SZ,
                str(requirements_path),
            )
            policy_written = True

            repo = scratch / "repo"
            repo.mkdir()
            base_env = os.environ.copy()
            base_env.pop("CODEX_API_KEY", None)
            base_env.pop("OPENAI_API_KEY", None)
            base_env["DISABLE_TELEMETRY"] = "1"
            for command in (
                ["git", "init", "-b", "main"],
                ["git", "config", "user.name", "AI-1197 Proof"],
                ["git", "config", "user.email", "proof@invalid.example"],
            ):
                result = run(command, repo, base_env)
                require(result.returncode == 0, f"scratch Git setup failed: {command[1]}")
            (repo / "proof.txt").write_text("before\n", encoding="utf-8")
            require(run(["git", "add", "proof.txt"], repo, base_env).returncode == 0, "Git add failed")
            require(run(["git", "commit", "-m", "before"], repo, base_env).returncode == 0, "first commit failed")
            (repo / "proof.txt").write_text("after\n", encoding="utf-8")
            require(run(["git", "add", "proof.txt"], repo, base_env).returncode == 0, "second Git add failed")
            require(run(["git", "commit", "-m", "after"], repo, base_env).returncode == 0, "second commit failed")

            helper = ROOT / "skills" / "autoreview" / "scripts" / "autoreview"
            release_source = run(
                ["git", "show", f"{RELEASE_COMMIT}:skills/autoreview/scripts/autoreview"],
                ROOT,
                base_env,
            )
            require(release_source.returncode == 0, "v0.12.0 helper was unavailable")
            release_helper = scratch / "autoreview-v0.12.0"
            release_helper.write_text(release_source.stdout, encoding="utf-8")

            trace = scratch / "codex-invocations.jsonl"
            exec_marker = scratch / "codex-exec-started"
            wrapper_script = scratch / "codex-wrapper.py"
            wrapper_script.write_text(
                "\n".join((
                    "import json",
                    "import os",
                    "from pathlib import Path",
                    "import subprocess",
                    "import sys",
                    f"codex = {json.dumps(codex)}",
                    f"trace = Path({json.dumps(str(trace))})",
                    f"marker = Path({json.dumps(str(exec_marker))})",
                    f"authapi = {json.dumps(f'http://127.0.0.1:{port}')}",
                    "with trace.open('a', encoding='utf-8') as output:",
                    "    output.write(json.dumps(sys.argv[1:]) + '\\n')",
                    "if 'exec' in sys.argv[1:]:",
                    "    marker.write_text('started', encoding='utf-8')",
                    "environment = os.environ.copy()",
                    "if sys.argv[-2:] == ['login', 'status']:",
                    "    environment['CODEX_AUTHAPI_BASE_URL'] = authapi",
                    "result = subprocess.run([codex, *sys.argv[1:]], stdin=sys.stdin.buffer, "
                    "stdout=sys.stdout.buffer, stderr=sys.stderr.buffer, env=environment, check=False)",
                    "raise SystemExit(result.returncode)",
                    "",
                )),
                encoding="utf-8",
            )
            wrapper = scratch / "codex-wrapper.cmd"
            wrapper.write_text(
                f'@echo off\r\n"{sys.executable}" "{wrapper_script}" %*\r\n',
                encoding="utf-8",
            )

            def review(
                helper_path: Path,
                review_env: dict[str, str],
                status_path: Path,
                scenario: str,
                *,
                allow_local_login_status: bool = False,
            ) -> list[str | None]:
                if exec_marker.exists():
                    exec_marker.unlink()
                before_headers = len(ProofHandler.authorization_headers)
                before_trace = len(trace_lines(trace))
                ProofHandler.exec_marker = exec_marker
                ProofHandler.requests_before_exec.clear()
                try:
                    result = run(
                        [
                            sys.executable,
                            str(helper_path),
                            "--mode",
                            "branch",
                            "--base",
                            "HEAD~1",
                            "--codex-bin",
                            str(wrapper),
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
                finally:
                    ProofHandler.exec_marker = None
                require(result.returncode != 0, f"disposable {scenario} review unexpectedly succeeded")
                require(status_path.is_file(), f"{scenario} status was absent")
                status = json.loads(status_path.read_text(encoding="utf-8"))
                require(isinstance(status, dict), f"{scenario} status was invalid")
                require(status.get("reviewer_exit_code") is not None, f"{scenario} reviewer did not launch")
                invocations = trace_lines(trace)[before_trace:]
                require(any("exec" in invocation for invocation in invocations), f"{scenario} missed codex exec")
                login_status_invocations = [
                    invocation
                    for invocation in invocations
                    if invocation[-2:] == ["login", "status"]
                ]
                if allow_local_login_status:
                    require(
                        len(login_status_invocations) == 1,
                        f"{scenario} changed the bounded login-status probe",
                    )
                else:
                    require(
                        not login_status_invocations,
                        f"{scenario} invoked login status",
                    )
                require(
                    not any(ProofHandler.requests_before_exec),
                    f"{scenario} authenticated before codex exec",
                )
                diagnostic = result.stdout + result.stderr
                require(
                    SYNTHETIC_KEYRING_KEY not in diagnostic
                    and SYNTHETIC_PROVIDER_KEY not in diagnostic,
                    f"synthetic key appeared in {scenario} diagnostics",
                )
                require(
                    SYNTHETIC_FILE_KEY not in diagnostic
                    and SYNTHETIC_OTHER_KEYRING_KEY not in diagnostic,
                    f"synthetic account appeared in {scenario} diagnostics",
                )
                print(
                    scenario.replace(" ", "_")
                    + "_stderr="
                    + result.stderr[-2000:].replace(str(scratch), "<scratch>")
                )
                return ProofHandler.authorization_headers[before_headers:]

            system_config.write_text(
                "\n".join((
                    'model_provider = "gateway"',
                    "",
                    "[features]",
                    "secret_auth_storage = false",
                    "",
                    "[model_providers.gateway]",
                    'name = "AI-1197 registry keyring provider"',
                    f'base_url = "http://127.0.0.1:{port}/v1"',
                    'wire_api = "responses"',
                    "requires_openai_auth = true",
                    "request_max_retries = 0",
                    "stream_max_retries = 0",
                    "",
                )),
                encoding="utf-8",
            )
            requirements_path.write_text(
                'cli_auth_credentials_store = "keyring"\n',
                encoding="utf-8",
            )
            keyring_home = scratch / "keyring-home"
            keyring_home.mkdir()
            (keyring_home / "config.toml").write_text(
                f'openai_base_url = "http://127.0.0.1:{port}/v1"\n',
                encoding="utf-8",
            )
            keyring_env = base_env.copy()
            keyring_env["CODEX_HOME"] = str(keyring_home)
            keyring_env["CODEX_AUTHAPI_BASE_URL"] = f"http://127.0.0.1:{port}"
            seeded = run(
                [
                    codex,
                    "-c",
                    "features.secret_auth_storage=false",
                    "-c",
                    'cli_auth_credentials_store="keyring"',
                    "login",
                    "--with-api-key",
                ],
                repo,
                keyring_env,
                input_text=SYNTHETIC_KEYRING_KEY,
            )
            require(seeded.returncode == 0, "registry keyring account could not be seeded")
            require(not (keyring_home / "auth.json").exists(), "registry keyring proof created file auth")
            release_headers = review(
                release_helper,
                keyring_env,
                scratch / "release-keyring-status.json",
                "release registry keyring",
            )
            candidate_headers = review(
                helper,
                keyring_env,
                scratch / "candidate-keyring-status.json",
                "candidate registry keyring",
            )
            expected_keyring_header = f"Bearer {SYNTHETIC_KEYRING_KEY}"
            require(release_headers, "release registry keyring missed the endpoint")
            require(candidate_headers, "candidate registry keyring missed the endpoint")
            require(
                all(header == expected_keyring_header for header in release_headers),
                "release registry keyring account changed",
            )
            require(
                all(header == expected_keyring_header for header in candidate_headers),
                "candidate registry keyring account changed",
            )

            system_config.write_text(
                "\n".join((
                    "[features]",
                    "secret_auth_storage = false",
                    "",
                    "[model_providers.gateway]",
                    'name = "AI-1197 registry provider"',
                    f'base_url = "http://127.0.0.1:{port}/v1"',
                    f'env_key = "{PROVIDER_ENV_KEY}"',
                    'wire_api = "responses"',
                    "requires_openai_auth = true",
                    "request_max_retries = 0",
                    "stream_max_retries = 0",
                    "",
                )),
                encoding="utf-8",
            )
            requirements_path.write_text('model_provider = "gateway"\n', encoding="utf-8")
            provider_home = scratch / "provider-home"
            provider_home.mkdir()
            (provider_home / "config.toml").write_text(
                'cli_auth_credentials_store = "file"\n',
                encoding="utf-8",
            )
            provider_env = base_env.copy()
            provider_env["CODEX_HOME"] = str(provider_home)
            empty_status = run(
                [codex, "-c", 'cli_auth_credentials_store="file"', "login", "status"],
                repo,
                provider_env,
            )
            empty_lines = [
                line.strip()
                for line in (empty_status.stdout + "\n" + empty_status.stderr).splitlines()
                if line.strip()
            ]
            require(
                empty_status.returncode == 1 and empty_lines == ["Not logged in"],
                "registry provider account storage was not empty",
            )
            provider_env[PROVIDER_ENV_KEY] = SYNTHETIC_PROVIDER_KEY
            provider_headers = review(
                helper,
                provider_env,
                scratch / "candidate-provider-status.json",
                "candidate registry provider",
                allow_local_login_status=True,
            )
            expected_provider_header = f"Bearer {SYNTHETIC_PROVIDER_KEY}"
            require(provider_headers, "registry provider missed the endpoint")
            require(
                all(header == expected_provider_header for header in provider_headers),
                "registry provider credential changed",
            )

            system_config.write_text(
                "\n".join((
                    'model_provider = "gateway"',
                    "",
                    "[features]",
                    "secret_auth_storage = false",
                    "",
                    "[model_providers.gateway]",
                    'name = "AI-1197 registry account provider"',
                    f'base_url = "http://127.0.0.1:{port}/v1"',
                    'wire_api = "responses"',
                    "requires_openai_auth = true",
                    "request_max_retries = 0",
                    "stream_max_retries = 0",
                    "",
                )),
                encoding="utf-8",
            )
            dual_home = scratch / "dual-account-home"
            dual_home.mkdir()
            # Keep the operator preference unset: v0.12.0 stages an existing
            # file account in that state, while the candidate preserves the
            # managed native `auto` selection between keyring and file stores.
            (dual_home / "config.toml").write_text("", encoding="utf-8")
            dual_env = base_env.copy()
            dual_env["CODEX_HOME"] = str(dual_home)
            dual_env["CODEX_AUTHAPI_BASE_URL"] = f"http://127.0.0.1:{port}"
            dual_keyring_seeded = run(
                [
                    codex,
                    "-c",
                    "features.secret_auth_storage=false",
                    "-c",
                    'cli_auth_credentials_store="keyring"',
                    "login",
                    "--with-api-key",
                ],
                repo,
                dual_env,
                input_text=SYNTHETIC_OTHER_KEYRING_KEY,
            )
            require(
                dual_keyring_seeded.returncode == 0,
                "dual-account keyring could not be seeded",
            )
            dual_file_seeded = run(
                [
                    codex,
                    "-c",
                    'cli_auth_credentials_store="file"',
                    "login",
                    "--with-api-key",
                ],
                repo,
                dual_env,
                input_text=SYNTHETIC_FILE_KEY,
            )
            require(dual_file_seeded.returncode == 0, "dual-account file auth could not be seeded")
            dual_auth_path = dual_home / "auth.json"
            require(dual_auth_path.is_file(), "dual-account file auth was absent")
            dual_auth_before = dual_auth_path.read_bytes()
            default_requirements.write_text(
                'cli_auth_credentials_store = "auto"\n',
                encoding="utf-8",
            )
            winreg.SetValueEx(
                policy_key,
                "RequirementsPath",
                0,
                winreg.REG_DWORD,
                7,
            )
            dword_release_headers = review(
                release_helper,
                dual_env,
                scratch / "release-dword-status.json",
                "release DWORD policy",
            )
            dword_candidate_headers = review(
                helper,
                dual_env,
                scratch / "candidate-dword-status.json",
                "candidate DWORD policy",
            )
            expected_file_header = f"Bearer {SYNTHETIC_FILE_KEY}"
            expected_keyring_header = f"Bearer {SYNTHETIC_OTHER_KEYRING_KEY}"
            require(dword_release_headers, "release DWORD policy missed the endpoint")
            require(dword_candidate_headers, "candidate DWORD policy missed the endpoint")
            require(
                all(header == expected_file_header for header in dword_release_headers),
                "release DWORD policy changed the file account",
            )
            require(
                all(header == expected_keyring_header for header in dword_candidate_headers),
                "candidate DWORD policy did not preserve native auto selection",
            )
            require(dual_auth_path.read_bytes() == dual_auth_before, "DWORD policy changed auth.json")

            requirements_path.write_text(
                'cli_auth_credentials_store = "auto"\n',
                encoding="utf-8",
            )
            winreg.SetValueEx(
                policy_key,
                "RequirementsPath",
                0,
                winreg.REG_MULTI_SZ,
                [str(requirements_path)],
            )
            multi_release_headers = review(
                release_helper,
                dual_env,
                scratch / "release-multi-status.json",
                "release multi-string policy",
            )
            multi_candidate_headers = review(
                helper,
                dual_env,
                scratch / "candidate-multi-status.json",
                "candidate multi-string policy",
            )
            require(multi_release_headers, "release multi-string policy missed the endpoint")
            require(multi_candidate_headers, "candidate multi-string policy missed the endpoint")
            require(
                all(header == expected_file_header for header in multi_release_headers),
                "release multi-string policy changed the file account",
            )
            require(
                all(header == expected_keyring_header for header in multi_candidate_headers),
                "candidate multi-string policy did not preserve native auto selection",
            )
            require(
                dual_auth_path.read_bytes() == dual_auth_before,
                "multi-string policy changed auth.json",
            )
            winreg.DeleteValue(policy_key, "RequirementsPath")
            default_requirements.unlink()
            dual_keyring_status = run(
                [
                    codex,
                    "-c",
                    "features.secret_auth_storage=false",
                    "-c",
                    'cli_auth_credentials_store="keyring"',
                    "login",
                    "status",
                ],
                repo,
                dual_env,
            )
            require(
                dual_keyring_status.returncode == 0,
                "dual-account keyring changed",
            )
            dual_logged_out = run(
                [
                    codex,
                    "-c",
                    "features.secret_auth_storage=false",
                    "-c",
                    'cli_auth_credentials_store="keyring"',
                    "logout",
                ],
                repo,
                dual_env,
            )
            require(dual_logged_out.returncode == 0, "dual-account keyring cleanup failed")

            logged_out = run(
                [
                    codex,
                    "-c",
                    "features.secret_auth_storage=false",
                    "-c",
                    'cli_auth_credentials_store="keyring"',
                    "logout",
                ],
                repo,
                keyring_env,
            )
            require(logged_out.returncode == 0, "registry keyring cleanup failed")

            print(f"windows={sys.getwindowsversion().major}.{sys.getwindowsversion().minor}.{sys.getwindowsversion().build}")
            print(f"codex={version.stdout.strip()}")
            print(f"release_commit={RELEASE_COMMIT}")
            print("registry_requirements_nondefault=true")
            print("registry_keyring_empty_file_store=true")
            print("registry_keyring_preflight_http_requests=0")
            print("registry_keyring_login_status_invocations=0")
            print("registry_keyring_requests_before_exec=0")
            print("registry_release_keyring_endpoint_received=true")
            print("registry_candidate_keyring_endpoint_received=true")
            print("registry_keyring_account_preserved=true")
            print("registry_provider_empty_account_storage=true")
            print("registry_provider_login_status_local_only=true")
            print("registry_provider_requests_before_exec=0")
            print("registry_provider_endpoint_received=true")
            print("registry_dword_default_requirements=true")
            print("registry_dword_release_file_account=true")
            print("registry_dword_candidate_native_auto_keyring=true")
            print("registry_multi_string_requirements=true")
            print("registry_multi_string_release_file_account=true")
            print("registry_multi_string_candidate_native_auto_keyring=true")
            print("registry_dual_account_auth_bytes_unchanged=true")
            print("registry_dual_account_keyring_preserved=true")
    finally:
        if policy_written:
            try:
                winreg.DeleteValue(policy_key, "RequirementsPath")
            except FileNotFoundError:
                pass
        winreg.CloseKey(policy_key)
        for path in (system_config, default_requirements):
            if path.exists():
                path.unlink()
        server.shutdown()
        server.server_close()


if __name__ == "__main__":
    main()
