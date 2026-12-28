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
SYNTHETIC_KEY = "synthetic-ai-1197-macos-proof"


class ProofHandler(http.server.BaseHTTPRequestHandler):
    requests: list[tuple[str, bool]] = []

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        self.rfile.read(length)
        self.requests.append((
            self.path,
            self.headers.get("Authorization") == f"Bearer {SYNTHETIC_KEY}",
        ))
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
    require(not managed_path.exists(), "hosted runner already has a managed Codex preference")

    try:
        config = "\n".join((
            'model_provider = "gateway"',
            "",
            "[model_providers.gateway]",
            'name = "AI-1197 forced preference provider"',
            f'base_url = "http://127.0.0.1:{port}/v1"',
            'env_key = "OPENAI_API_KEY"',
            'wire_api = "responses"',
            "requires_openai_auth = true",
            "request_max_retries = 0",
            "stream_max_retries = 0",
            "",
        ))
        with tempfile.TemporaryDirectory(prefix="ai-1197-macos-proof-") as scratch_text:
            scratch = Path(scratch_text)
            preference = scratch / "com.openai.codex.plist"
            with preference.open("wb") as output:
                plistlib.dump({
                    "config_toml_base64": base64.b64encode(config.encode("utf-8")).decode("ascii"),
                }, output)
            installed = run(
                ["sudo", "install", "-d", "-m", "0755", str(managed_path.parent)],
                ROOT,
                os.environ.copy(),
            )
            require(installed.returncode == 0, "managed preference directory could not be created")
            installed = run(
                ["sudo", "install", "-m", "0644", str(preference), str(managed_path)],
                ROOT,
                os.environ.copy(),
            )
            require(installed.returncode == 0 and managed_path.is_file(), "managed preference was not installed")

            helper = ROOT / "skills" / "autoreview" / "scripts" / "autoreview"
            helper_module = runpy.run_path(str(helper))
            managed = helper_module["codex_macos_managed_config"]()
            require(managed is not None, "forced preference was not active")
            require(managed.get("model_provider") == "gateway", "forced provider was not discovered")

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
            require(run(["git", "commit", "-m", "before"], repo, env).returncode == 0, "first commit failed")
            (repo / "proof.txt").write_text("after\n", encoding="utf-8")
            require(run(["git", "add", "proof.txt"], repo, env).returncode == 0, "second Git add failed")
            require(run(["git", "commit", "-m", "after"], repo, env).returncode == 0, "second commit failed")

            status_path = scratch / "status.json"
            result = run(
                [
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
                    "--status-output",
                    str(status_path),
                    "--no-web-search",
                ],
                repo,
                env,
            )
            require(result.returncode != 0, "disposable forced-provider review unexpectedly succeeded")
            require(status_path.is_file(), "forced-provider review status was absent")
            status = json.loads(status_path.read_text(encoding="utf-8"))
            require(status.get("reviewer_exit_code") is not None, "forced-provider reviewer did not launch")
            require(ProofHandler.requests, "forced provider did not reach the endpoint")
            require(all(valid for _path, valid in ProofHandler.requests), "forced provider changed the synthetic key")
            require(SYNTHETIC_KEY not in result.stderr, "synthetic key appeared in diagnostics")

            print(f"macos={platform.platform()}")
            print(f"codex={version.stdout.strip()}")
            print("forced_preference_active=true")
            print("forced_provider_preserved=true")
            print(f"candidate_reviewer_exit={status['reviewer_exit_code']}")
            print("forced_provider_endpoint_received=true")
    finally:
        server.shutdown()
        server.server_close()
        if managed_path.exists():
            removed = run(
                ["sudo", "rm", "--", str(managed_path)],
                ROOT,
                os.environ.copy(),
            )
            require(removed.returncode == 0 and not managed_path.exists(), "managed preference cleanup failed")


if __name__ == "__main__":
    main()
