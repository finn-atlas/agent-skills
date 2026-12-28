#!/usr/bin/env python3
from __future__ import annotations

import base64
import http.server
import json
import os
import platform
import plistlib
import runpy
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
SYNTHETIC_KEYRING_KEY = "synthetic-ai-1197-macos-keyring-proof"
SYNTHETIC_FILE_KEY = "synthetic-ai-1197-macos-file-proof"
RELEASE_COMMIT = "f81a09ec6fc064dbdd8e3fd0da4f95efd0578857"


class ProofHandler(http.server.BaseHTTPRequestHandler):
    authorization_headers: list[str | None] = []

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        self.rfile.read(length)
        self.authorization_headers.append(self.headers.get("Authorization"))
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
    require(sys.platform == "darwin", "native macOS is required")
    codex = shutil.which("codex")
    require(codex is not None, "codex executable is unavailable")
    version = run([codex, "--version"], ROOT, os.environ.copy())
    require(version.returncode == 0 and "0.164.0" in version.stdout, "unexpected Codex version")

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), ProofHandler)
    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()
    port = server.server_address[1]
    managed_path = Path("/Library/Managed Preferences/com.openai.codex.plist")
    requirements_path = Path("/etc/codex/requirements.toml")
    require(not managed_path.exists(), "hosted runner already has a managed Codex preference")
    require(not requirements_path.exists(), "hosted runner already has managed requirements")

    keyring_env: dict[str, str] | None = None
    try:
        with tempfile.TemporaryDirectory(prefix="ai-1197-macos-proof-") as scratch_text:
            scratch = Path(scratch_text)
            codex_home = scratch / "codex-home"
            codex_home.mkdir()
            repo = scratch / "repo"
            repo.mkdir()
            env = os.environ.copy()
            env["CODEX_HOME"] = str(codex_home)
            env["OPENAI_BASE_URL"] = f"http://127.0.0.1:{port}/v1"
            env.pop("CODEX_API_KEY", None)
            env.pop("OPENAI_API_KEY", None)
            env["DISABLE_TELEMETRY"] = "1"
            keyring_env = env.copy()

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

            seeded_keyring = run(
                [codex, "-c", 'cli_auth_credentials_store="keyring"', "login", "--with-api-key"],
                repo,
                env,
                input_text=SYNTHETIC_KEYRING_KEY,
            )
            require(seeded_keyring.returncode == 0, "macOS keyring account could not be seeded")
            keyring_status = run(
                [codex, "-c", 'cli_auth_credentials_store="keyring"', "login", "status"],
                repo,
                env,
            )
            require(keyring_status.returncode == 0, "macOS keyring account was unavailable")
            seeded_file = run(
                [codex, "-c", 'cli_auth_credentials_store="file"', "login", "--with-api-key"],
                repo,
                env,
                input_text=SYNTHETIC_FILE_KEY,
            )
            require(seeded_file.returncode == 0, "macOS file account could not be seeded")
            auth_path = codex_home / "auth.json"
            require(auth_path.is_file(), "macOS file account was not written")
            auth_before = auth_path.read_bytes()
            file_status = run(
                [codex, "-c", 'cli_auth_credentials_store="file"', "login", "status"],
                repo,
                env,
            )
            require(file_status.returncode == 0, "macOS file account was unavailable")
            (codex_home / "config.toml").write_text(
                f'openai_base_url = "http://127.0.0.1:{port}/v1"\n',
                encoding="utf-8",
            )

            preference = scratch / "com.openai.codex.plist"
            managed_config = (
                'cli_auth_credentials_store = "keyring"\n'
                f'openai_base_url = "http://127.0.0.1:{port}/v1"\n'
            )
            with preference.open("wb") as output:
                plistlib.dump({
                    "config_toml_base64": base64.b64encode(
                        managed_config.encode("utf-8")
                    ).decode("ascii"),
                }, output)
            for command, message in (
                (["sudo", "install", "-d", "-m", "0755", str(managed_path.parent)],
                 "managed preference directory could not be created"),
                (["sudo", "install", "-m", "0644", str(preference), str(managed_path)],
                 "managed preference was not installed"),
                (["sudo", "install", "-d", "-m", "0755", str(requirements_path.parent)],
                 "managed requirements directory could not be created"),
            ):
                installed = run(command, ROOT, os.environ.copy())
                require(installed.returncode == 0, message)
            written = run(
                ["sudo", "tee", str(requirements_path)],
                ROOT,
                os.environ.copy(),
                input_text='cli_auth_credentials_store = "auto"\n',
            )
            require(written.returncode == 0 and requirements_path.is_file(), "requirements were not written")

            helper = ROOT / "skills" / "autoreview" / "scripts" / "autoreview"
            helper_module = runpy.run_path(str(helper))
            config_layer, requirements_layer = helper_module["codex_macos_managed_layers"]()
            require(
                config_layer == {
                    "cli_auth_credentials_store": "keyring",
                    "openai_base_url": f"http://127.0.0.1:{port}/v1",
                },
                "forced config preference was not active",
            )
            require(requirements_layer is None, "unexpected forced requirements preference was active")
            policy = helper_module["codex_system_auth_policy"]()
            require(policy is not None, "candidate policy was unavailable")
            require(policy.managed_credential_store == "auto", "filesystem requirements lost precedence")

            release_source = run(
                ["git", "show", f"{RELEASE_COMMIT}:skills/autoreview/scripts/autoreview"],
                ROOT,
                env,
            )
            require(release_source.returncode == 0, "v0.12.0 helper was unavailable")
            release_helper = scratch / "autoreview-v0.12.0"
            release_helper.write_text(release_source.stdout, encoding="utf-8")

            def account_review(
                helper_path: Path,
                status_path: Path,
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
                    env,
                )
                require(result.returncode != 0, "disposable macOS review unexpectedly succeeded")
                require(status_path.is_file(), "macOS review status was absent")
                status = json.loads(status_path.read_text(encoding="utf-8"))
                require(isinstance(status, dict), "macOS review status was invalid")
                require(status.get("reviewer_exit_code") is not None, "macOS reviewer did not launch")
                diagnostic = result.stdout + result.stderr
                require(
                    SYNTHETIC_KEYRING_KEY not in diagnostic and SYNTHETIC_FILE_KEY not in diagnostic,
                    "synthetic macOS key appeared in diagnostics",
                )
                return status, result

            requests_before_release = len(ProofHandler.authorization_headers)
            release_status, release_result = account_review(
                release_helper,
                scratch / "release-status.json",
            )
            release_headers = ProofHandler.authorization_headers[requests_before_release:]
            requests_before_candidate = len(ProofHandler.authorization_headers)
            candidate_status, candidate_result = account_review(
                helper,
                scratch / "candidate-status.json",
            )
            candidate_headers = ProofHandler.authorization_headers[requests_before_candidate:]
            expected_header = f"Bearer {SYNTHETIC_FILE_KEY}"
            require(release_headers, "v0.12.0 macOS review did not reach the endpoint")
            require(candidate_headers, "candidate macOS review did not reach the endpoint")
            require(all(header == expected_header for header in release_headers), "v0.12.0 macOS account changed")
            require(all(header == expected_header for header in candidate_headers), "candidate macOS account changed")
            require(auth_path.read_bytes() == auth_before, "macOS file account record changed")

            print(f"macos={platform.platform()}")
            print(f"codex={version.stdout.strip()}")
            print(f"release_commit={RELEASE_COMMIT}")
            print(f"release_reviewer_exit={release_status['reviewer_exit_code']}")
            print(f"candidate_reviewer_exit={candidate_status['reviewer_exit_code']}")
            print("active_config_preference_keyring=true")
            print("current_requirements_auto_precedence=true")
            print("release_file_account_preserved=true")
            print("candidate_file_account_preserved=true")
            for label, result in (("release", release_result), ("candidate", candidate_result)):
                print(f"{label}_stderr=" + result.stderr[-4000:].replace(str(scratch), "<scratch>"))
    finally:
        for path, label in (
            (requirements_path, "requirements"),
            (managed_path, "managed preference"),
        ):
            if path.exists():
                removed = run(["sudo", "rm", "--", str(path)], ROOT, os.environ.copy())
                require(removed.returncode == 0 and not path.exists(), f"{label} cleanup failed")
        if keyring_env is not None and codex is not None:
            run(
                [codex, "-c", 'cli_auth_credentials_store="keyring"', "logout"],
                ROOT,
                keyring_env,
            )
        server.shutdown()
        server.server_close()


if __name__ == "__main__":
    main()
