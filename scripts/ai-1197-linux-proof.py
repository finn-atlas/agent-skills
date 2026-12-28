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
SYNTHETIC_CODEX_KEY = "synthetic-ai-1197-linux-codex-proof"
SYNTHETIC_FILE_KEY = "synthetic-ai-1197-linux-file-proof"
SYNTHETIC_FALLBACK_KEY = "synthetic-ai-1197-linux-fallback-proof"
RELEASE_COMMIT = "f81a09ec6fc064dbdd8e3fd0da4f95efd0578857"


class ProofHandler(http.server.BaseHTTPRequestHandler):
    requests: list[tuple[str, bool]] = []
    authorization_headers: list[str | None] = []
    exec_marker: Path | None = None
    requests_before_exec: list[bool] = []

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        self.rfile.read(length)
        authorization = self.headers.get("Authorization")
        self.authorization_headers.append(authorization)
        self.requests_before_exec.append(
            self.exec_marker is not None and not self.exec_marker.exists()
        )
        self.requests.append((
            self.path,
            authorization in {
                f"Bearer {SYNTHETIC_KEY}",
                f"Bearer {SYNTHETIC_CODEX_KEY}",
                f"Bearer {SYNTHETIC_FILE_KEY}",
                f"Bearer {SYNTHETIC_FALLBACK_KEY}",
            },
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
    require(sys.platform == "linux", "native Linux is required")
    codex = os.environ.get("AI1197_CODEX") or shutil.which("codex")
    require(codex is not None, "codex executable is unavailable")
    version = run([codex, "--version"], ROOT, os.environ.copy())
    require(version.returncode == 0 and "0.164.0" in version.stdout, "unexpected Codex version")

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), ProofHandler)
    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()
    port = server.server_address[1]
    legacy_path = Path("/etc/codex/managed_config.toml")
    requirements_path = Path("/etc/codex/requirements.toml")
    installed_wrapper = Path("/usr/local/bin/ai1197-codex-wrapper")
    require(not legacy_path.exists(), "hosted runner already has legacy managed config")
    require(not requirements_path.exists(), "hosted runner already has managed requirements")
    require(not installed_wrapper.exists(), "hosted runner already has proof wrapper")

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
                "requirements could not be cleared for managed API proof",
            )
            written = run(
                ["sudo", "tee", str(legacy_path)],
                ROOT,
                os.environ.copy(),
                input_text=(
                    'forced_login_method = "api"\n'
                    f'openai_base_url = "http://127.0.0.1:{port}/v1"\n'
                ),
            )
            require(written.returncode == 0, "managed API policy was not written")
            (codex_home / "config.toml").write_text(
                'forced_login_method = "chatgpt"\n'
                f'openai_base_url = "http://127.0.0.1:{port}/v1"\n',
                encoding="utf-8",
            )
            managed_api_env = env.copy()
            managed_api_env.pop("OPENAI_API_KEY", None)
            managed_api_env["CODEX_API_KEY"] = SYNTHETIC_CODEX_KEY
            managed_api_env["OPENAI_BASE_URL"] = f"http://127.0.0.1:{port}/v1"
            requests_before_api = len(ProofHandler.authorization_headers)
            managed_api_status, managed_api_result = review(
                helper,
                scratch / "managed-api-status.json",
                managed_api_env,
            )
            api_headers = ProofHandler.authorization_headers[requests_before_api:]
            require(api_headers, "managed API review did not reach the endpoint")
            require(
                all(header == f"Bearer {SYNTHETIC_CODEX_KEY}" for header in api_headers),
                "managed API review changed the CODEX_API_KEY",
            )
            require(
                SYNTHETIC_CODEX_KEY not in managed_api_result.stdout + managed_api_result.stderr,
                "synthetic CODEX_API_KEY appeared in diagnostics",
            )

            codex_home.joinpath("config.toml").unlink()
            written = run(
                ["sudo", "tee", str(legacy_path)],
                ROOT,
                os.environ.copy(),
                input_text=(
                    'allowed_login_methods = ["chatgpt"]\n'
                    f'openai_base_url = "http://127.0.0.1:{port}/v1"\n'
                ),
            )
            require(written.returncode == 0, "legacy login allowlist was not written")
            legacy_allowlist_env = env.copy()
            legacy_allowlist_env.pop("OPENAI_API_KEY", None)
            legacy_allowlist_env["CODEX_API_KEY"] = SYNTHETIC_CODEX_KEY
            status_requests_before = len(ProofHandler.requests)
            legacy_allowlist_login = run(
                [codex, "login", "status"], repo, legacy_allowlist_env,
            )
            legacy_allowlist_lines = [
                line.strip()
                for line in (
                    legacy_allowlist_login.stdout
                    + "\n"
                    + legacy_allowlist_login.stderr
                ).splitlines()
                if line.strip()
            ]
            require(
                legacy_allowlist_login.returncode == 1
                and legacy_allowlist_lines == ["Not logged in"],
                "legacy allowlist setup did not keep account storage empty",
            )
            require(
                len(ProofHandler.requests) == status_requests_before,
                "legacy allowlist login status made an HTTP request",
            )
            headers_before = len(ProofHandler.authorization_headers)
            legacy_allowlist_status, legacy_allowlist_result = review(
                helper,
                scratch / "legacy-allowlist-status.json",
                legacy_allowlist_env,
            )
            legacy_allowlist_headers = ProofHandler.authorization_headers[headers_before:]
            require(
                legacy_allowlist_headers,
                "legacy allowlist review did not reach the endpoint",
            )
            require(
                all(
                    header == f"Bearer {SYNTHETIC_CODEX_KEY}"
                    for header in legacy_allowlist_headers
                ),
                "legacy allowlist review changed the CODEX_API_KEY",
            )
            require(
                SYNTHETIC_CODEX_KEY
                not in legacy_allowlist_result.stdout + legacy_allowlist_result.stderr,
                "legacy allowlist review disclosed the CODEX_API_KEY",
            )
            written = run(
                ["sudo", "tee", str(legacy_path)],
                ROOT,
                os.environ.copy(),
                input_text=(
                    'forced_login_method = "api"\n'
                    f'openai_base_url = "http://127.0.0.1:{port}/v1"\n'
                ),
            )
            require(written.returncode == 0, "managed API policy could not be restored")

            requirements_login_policy = 'allowed_login_methods = ["api", "chatgpt"]\n'
            written = run(
                ["sudo", "tee", str(requirements_path)],
                ROOT,
                os.environ.copy(),
                input_text=requirements_login_policy,
            )
            require(written.returncode == 0, "managed login requirements were not written")
            fallback_token = scratch / "fallback-token"
            fallback_token.write_text(
                f"#!/bin/sh\nprintf '%s\\n' '{SYNTHETIC_FALLBACK_KEY}'\n",
                encoding="utf-8",
            )
            fallback_token.chmod(0o700)
            source_home = scratch / "symlink-codex-home"
            source_home.mkdir()
            target_auth = scratch / "symlink-auth-target.json"
            target_auth.write_text(
                json.dumps({
                    "auth_mode": "apikey",
                    "OPENAI_API_KEY": SYNTHETIC_FILE_KEY,
                }),
                encoding="utf-8",
            )
            auth_link = source_home / "auth.json"
            auth_link.symlink_to(target_auth)
            source_home.joinpath("config.toml").write_text(
                "\n".join((
                    'model_provider = "review_api"',
                    'cli_auth_credentials_store = "file"',
                    'forced_login_method = "chatgpt"',
                    "",
                    "[model_providers.review_api]",
                    'name = "AI-1197 Linux fallback proof"',
                    'base_url = "https://api.openai.com/v1"',
                    'wire_api = "responses"',
                    "requires_openai_auth = false",
                    "",
                    "[model_providers.review_api.auth]",
                    f"command = {json.dumps(str(fallback_token))}",
                    "",
                )),
                encoding="utf-8",
            )
            exec_marker = scratch / "native-exec-started"
            trace = scratch / "native-wrapper-trace.jsonl"
            wrapper = scratch / "codex-wrapper"
            wrapper.write_text(
                "\n".join((
                    "#!/usr/bin/python3",
                    "import json, pathlib, subprocess, sys",
                    f"codex = {json.dumps(codex)}",
                    f"trace = pathlib.Path({json.dumps(str(trace))})",
                    f"exec_marker = pathlib.Path({json.dumps(str(exec_marker))})",
                    f"local_provider = {json.dumps('model_providers.review_api.base_url=' + json.dumps(f'http://127.0.0.1:{port}/v1'))}",
                    "arguments = sys.argv[1:]",
                    "if 'exec' in arguments:",
                    "    exec_marker.write_text('started', encoding='utf-8')",
                    "    using_fallback = any(item.startswith('model_providers.review_api.base_url=') for item in arguments)",
                    "    if using_fallback:",
                    "        arguments = [local_provider if item.startswith('model_providers.review_api.base_url=') else item for item in arguments]",
                    "        arguments[:0] = ['-c', 'model_providers.review_api.request_max_retries=0', '-c', 'model_providers.review_api.stream_max_retries=0']",
                    "    with trace.open('a', encoding='utf-8') as output:",
                    "        output.write(json.dumps(arguments) + '\\n')",
                    "result = subprocess.run([codex, *arguments], stdin=sys.stdin.buffer, stdout=sys.stdout.buffer, stderr=sys.stderr.buffer, check=False)",
                    "raise SystemExit(result.returncode)",
                    "",
                )),
                encoding="utf-8",
            )
            wrapper.chmod(0o700)
            installed = run(
                ["sudo", "install", "-m", "0755", str(wrapper), str(installed_wrapper)],
                ROOT,
                os.environ.copy(),
            )
            require(installed.returncode == 0, "system proof wrapper could not be installed")
            ProofHandler.exec_marker = exec_marker
            symlink_env = env.copy()
            symlink_env["CODEX_HOME"] = str(source_home)
            symlink_env.pop("OPENAI_API_KEY", None)
            symlink_env.pop("CODEX_API_KEY", None)

            def symlink_review(
                helper_path: Path,
                status_name: str,
                *,
                expect_file_account: bool,
            ) -> subprocess.CompletedProcess[str]:
                status_path = scratch / status_name
                exec_marker.unlink(missing_ok=True)
                trace_before = len(trace.read_text(encoding="utf-8").splitlines()) if trace.exists() else 0
                headers_before = len(ProofHandler.authorization_headers)
                pre_exec_before = len(ProofHandler.requests_before_exec)
                result = run(
                    [
                        sys.executable,
                        str(helper_path),
                        "--mode",
                        "branch",
                        "--base",
                        "HEAD~1",
                        "--codex-bin",
                        str(installed_wrapper),
                        "--model",
                        "proof-model",
                        "--engine-timeout-seconds",
                        "20",
                        "--status-output",
                        str(status_path),
                        "--no-web-search",
                    ],
                    repo,
                    symlink_env,
                )
                require(result.returncode != 0, "disposable symlink review unexpectedly succeeded")
                if not status_path.is_file():
                    diagnostic = (result.stdout + result.stderr)[-4000:]
                    for secret in (SYNTHETIC_FILE_KEY, SYNTHETIC_FALLBACK_KEY):
                        diagnostic = diagnostic.replace(secret, "<credential>")
                    print(
                        "symlink_missing_status_diagnostic="
                        + diagnostic.replace(str(scratch), "<scratch>")
                    )
                require(status_path.is_file(), "symlink review status was absent")
                status = json.loads(status_path.read_text(encoding="utf-8"))
                require(status.get("reviewer_exit_code") is not None, "native reviewer did not launch")
                invocations = [
                    json.loads(line)
                    for line in trace.read_text(encoding="utf-8").splitlines()[trace_before:]
                ]
                exec_invocations = [arguments for arguments in invocations if "exec" in arguments]
                require(exec_invocations, "native Codex execution was skipped")
                require(
                    all(not any('model_provider="review_api"' in item for item in arguments)
                        for arguments in exec_invocations),
                    "configured fallback was selected before native startup",
                )
                require(
                    not any(ProofHandler.requests_before_exec[pre_exec_before:]),
                    "the endpoint received a request before native Codex execution",
                )
                headers = ProofHandler.authorization_headers[headers_before:]
                if expect_file_account:
                    if not headers:
                        diagnostic = result.stdout + result.stderr
                        for secret in (SYNTHETIC_FILE_KEY, SYNTHETIC_FALLBACK_KEY):
                            diagnostic = diagnostic.replace(secret, "<credential>")
                        print(
                            "symlink_no_endpoint_diagnostic="
                            + diagnostic[-4000:].replace(str(scratch), "<scratch>")
                        )
                        print(
                            "symlink_no_endpoint_exec_args="
                            + json.dumps(exec_invocations).replace(str(scratch), "<scratch>")
                        )
                    require(headers, "native file account did not reach the endpoint")
                    require(
                        all(header == f"Bearer {SYNTHETIC_FILE_KEY}" for header in headers),
                        "native startup changed the file account",
                    )
                else:
                    require(not headers, "malformed file account reached the endpoint")
                diagnostic = result.stdout + result.stderr
                require(
                    all(secret not in diagnostic for secret in (
                        SYNTHETIC_FILE_KEY, SYNTHETIC_FALLBACK_KEY,
                    )),
                    "synthetic proof credential appeared in diagnostics",
                )
                return result

            target_before = target_auth.read_bytes()
            release_symlink_result = symlink_review(
                release_helper,
                "release-symlink-managed-api-status.json",
                expect_file_account=True,
            )
            candidate_symlink_result = symlink_review(
                helper,
                "candidate-symlink-managed-api-status.json",
                expect_file_account=True,
            )
            require(auth_link.is_symlink(), "file account symlink changed")
            require(target_auth.read_bytes() == target_before, "file account target changed")

            written = run(
                ["sudo", "tee", str(legacy_path)],
                ROOT,
                os.environ.copy(),
                input_text=f'openai_base_url = "http://127.0.0.1:{port}/v1"\n',
            )
            require(written.returncode == 0, "API-excluding legacy policy was not written")
            malformed_bytes = b'{"auth_mode":"apikey","OPENAI_API_KEY":42}'
            target_auth.write_bytes(malformed_bytes)
            malformed_result = symlink_review(
                helper,
                "candidate-malformed-symlink-status.json",
                expect_file_account=False,
            )
            require(auth_link.is_symlink(), "malformed file account symlink changed")
            require(target_auth.read_bytes() == malformed_bytes, "malformed file account changed")

            print(f"linux={platform.platform()}")
            print(f"codex={version.stdout.strip()}")
            print(f"release_commit={RELEASE_COMMIT}")
            print(f"release_reviewer_exit={release_status['reviewer_exit_code']}")
            print(f"candidate_reviewer_exit={candidate_status['reviewer_exit_code']}")
            print("empty_account_storage=true")
            print("codex_api_key_unset=true")
            print("required_provider_precedence=true")
            print("legacy_openai_provider_ignored=true")
            print(f"managed_api_reviewer_exit={managed_api_status['reviewer_exit_code']}")
            print("legacy_managed_api_overrode_operator_chatgpt=true")
            print("managed_api_codex_key_endpoint_received=true")
            print(f"legacy_allowlist_reviewer_exit={legacy_allowlist_status['reviewer_exit_code']}")
            print("legacy_allowlist_ignored_by_native=true")
            print("legacy_allowlist_codex_key_endpoint_received=true")
            print("release_symlink_legacy_api_native=true")
            print("candidate_symlink_legacy_api_native=true")
            print("symlink_file_identity_preserved=true")
            print("symlink_auth_bytes_preserved=true")
            print("fallback_not_selected_early=true")
            print("fallback_pre_exec_requests=0")
            print("malformed_api_key_deferred_to_native=true")
            print("malformed_auth_bytes_preserved=true")
            for label, result in (("release", release_result), ("candidate", candidate_result)):
                diagnostic = result.stderr[-4000:].replace(str(scratch), "<scratch>")
                print(f"{label}_stderr=" + diagnostic)
            for label, result in (
                ("release_symlink", release_symlink_result),
                ("candidate_symlink", candidate_symlink_result),
                ("malformed_symlink", malformed_result),
            ):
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
        if installed_wrapper.exists():
            removed = run(
                ["sudo", "rm", "--", str(installed_wrapper)],
                ROOT,
                os.environ.copy(),
            )
            require(
                removed.returncode == 0 and not installed_wrapper.exists(),
                "proof wrapper cleanup failed",
            )


if __name__ == "__main__":
    main()
