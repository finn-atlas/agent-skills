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


def run(command: list[str], cwd: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(command, cwd=cwd, env=env, text=True, capture_output=True, check=False)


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

        print(f"windows={sys.getwindowsversion().major}.{sys.getwindowsversion().minor}.{sys.getwindowsversion().build}")
        print(f"codex={version.stdout.strip()}")
        print("empty_account_storage=true")
        print("managed_mixed_case_env_key=true")
        print("shipped_helper_endpoint_received=true")
        print("synthetic_authorization_valid=true")
        print(f"helper_exit_after_disposable_response={helper_result.returncode}")
        print(f"helper_missing_provider_variable={missing_line[:500]}")

    server.shutdown()
    server.server_close()


if __name__ == "__main__":
    main()
