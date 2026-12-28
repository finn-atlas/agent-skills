#!/usr/bin/env python3
from __future__ import annotations

import http.server
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
SYNTHETIC_KEY = "synthetic-ai-1197-linux-proof"
RELEASE_COMMIT = "f81a09ec6fc064dbdd8e3fd0da4f95efd0578857"


class ProofHandler(http.server.BaseHTTPRequestHandler):
    requests: list[tuple[str, bool]] = []

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        self.rfile.read(length)
        self.requests.append(
            (self.path, self.headers.get("Authorization") == f"Bearer {SYNTHETIC_KEY}")
        )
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
    require(sys.platform == "linux", "native Linux is required")
    codex = shutil.which("codex-ai1197") or shutil.which("codex")
    require(codex is not None, "codex executable is unavailable")
    version = run([codex, "--version"], ROOT, os.environ.copy())
    require(version.returncode == 0 and "0.164.0" in version.stdout, "unexpected Codex version")

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), ProofHandler)
    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()
    port = server.server_address[1]
    legacy_path = Path("/etc/codex/managed_config.toml")
    requirements_path = Path("/etc/codex/requirements.toml")
    require(not legacy_path.exists(), "hosted runner already has legacy managed config")
    require(not requirements_path.exists(), "hosted runner already has managed requirements")

    try:
        installed = run(
            ["sudo", "install", "-d", "-m", "0755", str(legacy_path.parent)],
            ROOT,
            os.environ.copy(),
        )
        require(installed.returncode == 0, "legacy config directory could not be created")
        requirements_config = "\n".join(
            [
                'model_provider = "gateway"',
                'allowed_model_providers = ["gateway"]',
                "",
                "[model_providers.gateway]",
                'name = "AI-1197 required provider"',
                f'base_url = "http://127.0.0.1:{port}/v1"',
                'env_key = "OPENAI_API_KEY"',
                'wire_api = "responses"',
                "requires_openai_auth = true",
                "request_max_retries = 0",
                "stream_max_retries = 0",
                "",
            ]
        )
        legacy_config = 'model_provider = "openai"\n'
        with tempfile.TemporaryDirectory(prefix="ai-1197-linux-proof-") as scratch_text:
            scratch = Path(scratch_text)
            codex_home = scratch / "empty-codex-home"
            codex_home.mkdir()
            repo = scratch / "repo"
            repo.mkdir()
            env = os.environ.copy()
            env["CODEX_HOME"] = str(codex_home)
            env["OPENAI_API_KEY"] = SYNTHETIC_KEY
            env.pop("CODEX_API_KEY", None)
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
            require(
                run(["git", "commit", "-m", "before"], repo, env).returncode == 0,
                "first commit failed",
            )
            (repo / "proof.txt").write_text("after\n", encoding="utf-8")
            require(
                run(["git", "add", "proof.txt"], repo, env).returncode == 0,
                "second Git add failed",
            )
            require(
                run(["git", "commit", "-m", "after"], repo, env).returncode == 0,
                "second commit failed",
            )

            login_env = env.copy()
            login_env.pop("OPENAI_API_KEY", None)
            login = run([codex, "login", "status"], repo, login_env)
            login_lines = [
                line.strip()
                for line in (login.stdout + "\n" + login.stderr).splitlines()
                if line.strip()
            ]
            require(
                SYNTHETIC_KEY not in login.stdout + login.stderr,
                "synthetic key appeared in login status",
            )
            print(f"empty_login_exit={login.returncode}")
            print(f"empty_login_line_count={len(login_lines)}")
            print(f"empty_login_not_logged_in={'Not logged in' in login_lines}")
            require(
                login.returncode == 1 and "Not logged in" in login_lines,
                "account storage was not empty",
            )
            written = run(
                ["sudo", "tee", str(requirements_path)],
                ROOT,
                os.environ.copy(),
                input_text=requirements_config,
            )
            require(
                written.returncode == 0 and requirements_path.is_file(),
                "managed requirements were not written",
            )
            written = run(
                ["sudo", "tee", str(legacy_path)],
                ROOT,
                os.environ.copy(),
                input_text=legacy_config,
            )
            require(
                written.returncode == 0 and legacy_path.is_file(),
                "legacy managed config was not written",
            )

            release_source = run(
                [
                    "git",
                    "show",
                    f"{RELEASE_COMMIT}:skills/autoreview/scripts/autoreview",
                ],
                ROOT,
                env,
            )
            require(release_source.returncode == 0, "v0.12.0 helper was unavailable")
            release_helper = scratch / "autoreview-v0.12.0"
            release_helper.write_text(release_source.stdout, encoding="utf-8")
            helper = ROOT / "skills" / "autoreview" / "scripts" / "autoreview"

            def review(
                helper_path: Path,
                status_path: Path,
                review_env: dict[str, str] | None = None,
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
                    review_env or env,
                )
                require(result.returncode != 0, "disposable required-provider review unexpectedly succeeded")
                if not status_path.is_file():
                    diagnostic = "\n".join((result.stdout, result.stderr))[-4000:]
                    require(
                        SYNTHETIC_KEY not in diagnostic,
                        "synthetic key appeared in missing-status diagnostic",
                    )
                    print(
                        "missing_status_diagnostic="
                        + diagnostic.replace(str(scratch), "<scratch>")
                    )
                require(status_path.is_file(), "required-provider review status was absent")
                status = json.loads(status_path.read_text(encoding="utf-8"))
                require(isinstance(status, dict), "legacy-provider review status was invalid")
                require(
                    status.get("reviewer_exit_code") is not None,
                    "required-provider reviewer did not launch",
                )
                require(SYNTHETIC_KEY not in result.stderr, "synthetic key appeared in diagnostics")
                return status, result

            requests_before = len(ProofHandler.requests)
            release_status, release_result = review(
                release_helper,
                scratch / "release-status.json",
            )
            candidate_status, candidate_result = review(
                helper,
                scratch / "candidate-status.json",
            )
            requests = ProofHandler.requests[requests_before:]
            require(len(requests) >= 2, "required-provider reviews did not reach the endpoint")
            require(all(valid for _path, valid in requests), "required provider changed the synthetic key")

            removed = run(
                ["sudo", "rm", "--", str(requirements_path)],
                ROOT,
                os.environ.copy(),
            )
            require(
                removed.returncode == 0 and not requirements_path.exists(),
                "provider requirements could not be removed",
            )
            removed = run(
                ["sudo", "rm", "--", str(legacy_path)],
                ROOT,
                os.environ.copy(),
            )
            require(
                removed.returncode == 0 and not legacy_path.exists(),
                "legacy provider config could not be removed",
            )
            managed_api_config = 'allowed_login_methods = ["api"]\n'
            written = run(
                ["sudo", "tee", str(requirements_path)],
                ROOT,
                os.environ.copy(),
                input_text=managed_api_config,
            )
            require(written.returncode == 0, "managed API policy could not be written")
            (codex_home / "config.toml").write_text(
                'cli_auth_credentials_store = "file"\n'
                'forced_login_method = "chatgpt"\n'
                f'openai_base_url = "http://127.0.0.1:{port}/v1"\n',
                encoding="utf-8",
            )
            api_env = env.copy()
            api_env.pop("OPENAI_API_KEY", None)
            api_env["CODEX_API_KEY"] = SYNTHETIC_KEY
            requests_before_api_policy = len(ProofHandler.requests)
            release_api_status, release_api_result = review(
                release_helper,
                scratch / "release-api-policy-status.json",
                api_env,
            )
            candidate_api_status, candidate_api_result = review(
                helper,
                scratch / "candidate-api-policy-status.json",
                api_env,
            )
            api_policy_requests = ProofHandler.requests[requests_before_api_policy:]
            print(f"managed_api_policy_request_count={len(api_policy_requests)}")
            for label, result in (
                ("release_api_policy", release_api_result),
                ("candidate_api_policy", candidate_api_result),
            ):
                diagnostic = result.stderr[-4000:].replace(str(scratch), "<scratch>")
                require(SYNTHETIC_KEY not in diagnostic, "synthetic key appeared in API policy diagnostic")
                print(f"{label}_stderr=" + diagnostic)
            require(
                len(api_policy_requests) >= 2,
                "managed API policy reviews did not reach the endpoint",
            )
            require(
                all(valid for _path, valid in api_policy_requests),
                "managed API policy changed the synthetic key",
            )

            print(f"linux={platform.platform()}")
            print(f"codex={version.stdout.strip()}")
            print(f"release_commit={RELEASE_COMMIT}")
            print(f"release_reviewer_exit={release_status['reviewer_exit_code']}")
            print(f"candidate_reviewer_exit={candidate_status['reviewer_exit_code']}")
            print("empty_account_storage=true")
            print("codex_api_key_unset=true")
            print("required_provider_precedence=true")
            print("legacy_openai_provider_ignored=true")
            print(f"release_api_policy_reviewer_exit={release_api_status['reviewer_exit_code']}")
            print(f"candidate_api_policy_reviewer_exit={candidate_api_status['reviewer_exit_code']}")
            print("managed_api_policy_overrides_operator_chatgpt=true")
            print("managed_api_key_endpoint_received=true")
            for label, result in (("release", release_result), ("candidate", candidate_result)):
                diagnostic = result.stderr[-4000:].replace(str(scratch), "<scratch>")
                print(f"{label}_stderr=" + diagnostic)
    finally:
        server.shutdown()
        server.server_close()
        if requirements_path.exists():
            removed = run(
                ["sudo", "rm", "--", str(requirements_path)],
                ROOT,
                os.environ.copy(),
            )
            require(
                removed.returncode == 0 and not requirements_path.exists(),
                "requirements cleanup failed",
            )
        if legacy_path.exists():
            removed = run(
                ["sudo", "rm", "--", str(legacy_path)],
                ROOT,
                os.environ.copy(),
            )
            require(removed.returncode == 0 and not legacy_path.exists(), "legacy config cleanup failed")


if __name__ == "__main__":
    main()
