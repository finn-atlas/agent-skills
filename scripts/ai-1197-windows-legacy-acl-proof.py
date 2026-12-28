#!/usr/bin/env python3
from __future__ import annotations

import http.server
import json
import os
import runpy
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
SYNTHETIC_KEY = "synthetic-ai-1197-py311-proof"
SYNTHETIC_FALLBACK_KEY = "synthetic-ai-1197-py311-fallback-proof"
RELEASE_COMMIT = "f81a09ec6fc064dbdd8e3fd0da4f95efd0578857"


class ProofHandler(http.server.BaseHTTPRequestHandler):
    authorization_headers: list[str | None] = []
    requests_before_exec: list[bool] = []
    exec_marker: Path | None = None

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        self.rfile.read(length)
        self.authorization_headers.append(self.headers.get("Authorization"))
        self.requests_before_exec.append(
            self.exec_marker is None or not self.exec_marker.exists()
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


def icacls(path: Path, env: dict[str, str], *arguments: str) -> str:
    result = run(["icacls", str(path), *arguments], ROOT, env)
    require(result.returncode == 0, f"icacls failed for {path.name}")
    return result.stdout


def main() -> None:
    require(os.name == "nt", "native Windows is required")
    expected_version = tuple(
        int(part) for part in os.environ["AI1197_PYTHON_VERSION"].split(".")
    )
    require(
        sys.version_info[:3] == expected_version,
        "the selected legacy Python version is required",
    )
    codex = shutil.which("codex")
    require(codex is not None, "codex executable is unavailable")
    base_env = os.environ.copy()
    version = run([codex, "--version"], ROOT, base_env)
    require(
        version.returncode == 0 and "0.164.0" in version.stdout,
        "unexpected Codex version",
    )
    identity = run(
        [
            "powershell",
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            "[System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value",
        ],
        ROOT,
        base_env,
    )
    require(identity.returncode == 0 and identity.stdout.strip(), "user SID unavailable")
    user_sid = identity.stdout.strip()
    program_data = base_env.get("ProgramData") or base_env.get("PROGRAMDATA")
    if program_data is None:
        program_data = str(Path(base_env["SystemDrive"]) / "ProgramData")
    system_root = Path(program_data) / "OpenAI" / "Codex"
    system_config = system_root / "config.toml"
    system_requirements = system_root / "requirements.toml"
    require(not system_config.exists(), "hosted runner already has system Codex config")
    require(
        not system_requirements.exists(),
        "hosted runner already has managed Codex requirements",
    )
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), ProofHandler)
    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()
    port = server.server_address[1]
    created_system_root = not system_root.exists()
    runner_temp = Path(base_env["RUNNER_TEMP"])
    try:
        system_root.mkdir(parents=True, exist_ok=True)
        system_config.write_text(
            "\n".join((
                'model_provider = "openai"',
                'cli_auth_credentials_store = "file"',
                f'openai_base_url = "http://127.0.0.1:{port}/v1"',
                "",
                "[features]",
                "secret_auth_storage = false",
                "",
            )),
            encoding="utf-8",
        )
        with tempfile.TemporaryDirectory(
            prefix="ai-1197-py311-proof-", dir=runner_temp,
        ) as scratch_text:
            scratch = Path(scratch_text)
            repo = scratch / "repo"
            repo.mkdir()
            source_home = scratch / "source-codex-home"
            source_home.mkdir()
            icacls(source_home, base_env, "/inheritance:r")
            icacls(
                source_home,
                base_env,
                "/grant:r",
                f"*{user_sid}:(OI)(CI)F",
            )
            env = base_env.copy()
            env["CODEX_HOME"] = str(source_home)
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
            require(run(["git", "add", "proof.txt"], repo, env).returncode == 0, "second Git add failed")
            require(
                run(["git", "commit", "-m", "after"], repo, env).returncode == 0,
                "second commit failed",
            )
            seeded = run(
                [
                    codex,
                    "-c",
                    "features.secret_auth_storage=false",
                    "-c",
                    'cli_auth_credentials_store="file"',
                    "login",
                    "--with-api-key",
                ],
                repo,
                env,
                input_text=SYNTHETIC_KEY,
            )
            require(seeded.returncode == 0, "file account could not be seeded")
            auth_path = source_home / "auth.json"
            require(auth_path.is_file(), "file account was not written")
            auth_before = auth_path.read_bytes()
            shared_temp = scratch / "shared-temp"
            shared_temp.mkdir()
            icacls(shared_temp, base_env, "/inheritance:r")
            icacls(
                shared_temp,
                base_env,
                "/grant:r",
                f"*{user_sid}:(OI)(CI)F",
                "*S-1-5-32-545:(OI)(CI)M",
            )
            control = shared_temp / "mode-0700-control"
            control.mkdir(mode=0o700)
            control_acl = icacls(control, base_env)
            require(
                "builtin\\users" in control_acl.lower()
                and "(i)" in control_acl.lower(),
                "legacy Python control directory did not inherit the shared Users ACL",
            )
            trace = scratch / "wrapper-trace.jsonl"
            exec_marker = scratch / "exec-started"
            link_denial_marker = scratch / "runtime-link-denied"
            rewrite_review_api = scratch / "rewrite-review-api"
            native_home_override = scratch / "native-home-override"
            wrapper_script = scratch / "codex-wrapper.py"
            wrapper_script.write_text(
                "\n".join((
                    "import json",
                    "import os",
                    "from pathlib import Path",
                    "import subprocess",
                    "import sys",
                    "import time",
                    f"codex = {json.dumps(codex)}",
                    f"shared_temp = Path({json.dumps(str(shared_temp))})",
                    f"trace = Path({json.dumps(str(trace))})",
                    f"exec_marker = Path({json.dumps(str(exec_marker))})",
                    f"link_denial_marker = Path({json.dumps(str(link_denial_marker))})",
                    f"rewrite_review_api = Path({json.dumps(str(rewrite_review_api))})",
                    f"native_home_override = Path({json.dumps(str(native_home_override))})",
                    f"local_review_api = {json.dumps('model_providers.review_api.base_url=' + json.dumps(f'http://127.0.0.1:{port}/v1'))}",
                    "arguments = list(sys.argv[1:])",
                    "probe_homes = list(shared_temp.rglob('probe-codex-home'))",
                    "probe_auth = list(shared_temp.rglob('probe-codex-home/auth.json'))",
                    "if rewrite_review_api.exists() and 'exec' in arguments:",
                    "    arguments = [local_review_api if argument.startswith('model_providers.review_api.base_url=') else argument for argument in arguments]",
                    "    arguments[:0] = ['-c', 'model_providers.review_api.request_max_retries=0', '-c', 'model_providers.review_api.stream_max_retries=0']",
                    "with trace.open('a', encoding='utf-8') as output:",
                    "    output.write(json.dumps({'args': arguments, 'probe_homes': len(probe_homes), 'probe_auth': len(probe_auth)}) + '\\n')",
                    "if 'exec' in arguments:",
                    "    deadline = time.monotonic() + 5",
                    "    while not link_denial_marker.exists() and time.monotonic() < deadline:",
                    "        time.sleep(0.01)",
                    "    if rewrite_review_api.exists() and not link_denial_marker.exists() and not native_home_override.exists():",
                    "        raise SystemExit(70)",
                    "    exec_marker.write_text('started', encoding='utf-8')",
                    "child_env = os.environ.copy()",
                    "if 'exec' in arguments and native_home_override.exists():",
                    "    child_env['CODEX_HOME'] = native_home_override.read_text(encoding='utf-8')",
                    "result = subprocess.run([codex, *arguments], stdin=sys.stdin.buffer, stdout=sys.stdout.buffer, stderr=sys.stderr.buffer, check=False, env=child_env)",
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
            helper = ROOT / "skills" / "autoreview" / "scripts" / "autoreview"
            release_source = run(
                [
                    "git",
                    "show",
                    f"{RELEASE_COMMIT}:skills/autoreview/scripts/autoreview",
                ],
                ROOT,
                base_env,
            )
            require(release_source.returncode == 0, "v0.12.0 helper was unavailable")
            release_helper = scratch / "autoreview-v0.12.0"
            release_helper.write_text(release_source.stdout, encoding="utf-8")
            ProofHandler.exec_marker = exec_marker

            def review(
                codex_home: Path,
                status_name: str,
                *,
                expect_endpoint: bool = True,
            ) -> subprocess.CompletedProcess[str]:
                review_env = env.copy()
                review_env["CODEX_HOME"] = str(codex_home)
                review_env["TEMP"] = str(shared_temp)
                review_env["TMP"] = str(shared_temp)
                status_path = scratch / status_name
                if exec_marker.exists():
                    exec_marker.unlink()
                trace_before = len(trace.read_text(encoding="utf-8").splitlines()) if trace.exists() else 0
                requests_before = len(ProofHandler.authorization_headers)
                pre_exec_before = len(ProofHandler.requests_before_exec)
                result = run(
                    [
                        sys.executable,
                        str(helper),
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
                require(result.returncode != 0, "disposable review unexpectedly succeeded")
                require(status_path.is_file(), "review status was absent")
                status = json.loads(status_path.read_text(encoding="utf-8"))
                require(
                    status.get("reviewer_exit_code") is not None,
                    "native reviewer did not launch",
                )
                invocations = [
                    json.loads(line)
                    for line in trace.read_text(encoding="utf-8").splitlines()[trace_before:]
                ]
                require(
                    not any(
                        entry["args"][-2:] == ["login", "status"]
                        for entry in invocations
                    ),
                    "legacy Windows path ran the credential-bearing login probe",
                )
                require(
                    any("exec" in entry["args"] for entry in invocations),
                    "legacy Windows path did not preserve native Codex execution",
                )
                require(
                    all(
                        entry["probe_homes"] == 0 and entry["probe_auth"] == 0
                        for entry in invocations
                    ),
                    "legacy Windows path staged probe credentials in shared temporary storage",
                )
                headers = ProofHandler.authorization_headers[requests_before:]
                if expect_endpoint:
                    require(headers, "native Codex did not reach the endpoint")
                    require(
                        all(header == f"Bearer {SYNTHETIC_KEY}" for header in headers),
                        "native Codex changed the file account",
                    )
                require(
                    not any(ProofHandler.requests_before_exec[pre_exec_before:]),
                    "the endpoint received a request before native Codex execution",
                )
                return result

            def run_with_runtime_link_denied(
                command: list[str],
                command_env: dict[str, str],
            ) -> subprocess.CompletedProcess[str]:
                existing = set(shared_temp.glob("autoreview-codex-runtime.*"))
                if link_denial_marker.exists():
                    link_denial_marker.unlink()
                ready = threading.Event()
                stop = threading.Event()
                denied_homes: list[Path] = []

                def deny_link_creation() -> None:
                    while not stop.is_set():
                        for runtime_path in shared_temp.glob(
                            "autoreview-codex-runtime.*"
                        ):
                            runtime_home = runtime_path / "codex-home"
                            if runtime_path in existing or runtime_home in denied_homes:
                                continue
                            try:
                                runtime_home.mkdir(exist_ok=True)
                            except OSError:
                                continue
                            denied = run(
                                [
                                    "icacls",
                                    str(runtime_home),
                                    "/deny",
                                    f"*{user_sid}:(WD)",
                                ],
                                ROOT,
                                base_env,
                            )
                            if denied.returncode == 0:
                                denied_homes.append(runtime_home)
                                link_denial_marker.write_text(
                                    "denied", encoding="utf-8",
                                )
                                ready.set()
                        time.sleep(0.01)

                worker = threading.Thread(target=deny_link_creation, daemon=True)
                worker.start()
                try:
                    result = run(command, repo, command_env)
                finally:
                    stop.set()
                    worker.join(timeout=5)
                    for runtime_home in denied_homes:
                        if runtime_home.exists():
                            run(
                                [
                                    "icacls",
                                    str(runtime_home),
                                    "/remove:d",
                                    f"*{user_sid}",
                                ],
                                ROOT,
                                base_env,
                            )
                require(ready.is_set(), "Windows runtime link denial was not applied")
                return result

            def fallback_review(
                helper_path: Path,
                codex_home: Path,
                status_name: str,
                scenario: str,
                expected_probe_count: int,
            ) -> subprocess.CompletedProcess[str]:
                review_env = env.copy()
                review_env["CODEX_HOME"] = str(codex_home)
                review_env["TEMP"] = str(shared_temp)
                review_env["TMP"] = str(shared_temp)
                review_env.pop("CODEX_API_KEY", None)
                review_env.pop("OPENAI_API_KEY", None)
                status_path = scratch / status_name
                if exec_marker.exists():
                    exec_marker.unlink()
                trace_before = len(
                    trace.read_text(encoding="utf-8").splitlines()
                ) if trace.exists() else 0
                requests_before = len(ProofHandler.authorization_headers)
                pre_exec_before = len(ProofHandler.requests_before_exec)
                result = run_with_runtime_link_denied(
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
                        "--engine-timeout-seconds",
                        "20",
                        "--status-output",
                        str(status_path),
                        "--no-web-search",
                    ],
                    review_env,
                )
                require(result.returncode != 0, f"disposable {scenario} succeeded")
                require(status_path.is_file(), f"{scenario} status was absent")
                status = json.loads(status_path.read_text(encoding="utf-8"))
                require(
                    status.get("reviewer_exit_code") is not None,
                    f"{scenario} fallback did not start",
                )
                invocations = [
                    json.loads(line)
                    for line in trace.read_text(encoding="utf-8").splitlines()[
                        trace_before:
                    ]
                ]
                require(
                    sum(
                        entry["args"][-2:] == ["login", "status"]
                        for entry in invocations
                    ) == expected_probe_count,
                    f"{scenario} changed the expected login probe count",
                )
                require(
                    any("exec" in entry["args"] for entry in invocations),
                    f"{scenario} missed codex exec",
                )
                require(
                    all(
                        entry["probe_homes"] == 0 and entry["probe_auth"] == 0
                        for entry in invocations
                    ),
                    f"{scenario} staged probe credentials",
                )
                require(
                    not any(ProofHandler.requests_before_exec[pre_exec_before:]),
                    f"{scenario} made an HTTP request before codex exec",
                )
                headers = ProofHandler.authorization_headers[requests_before:]
                require(headers, f"{scenario} did not reach the endpoint")
                require(
                    all(
                        header == f"Bearer {SYNTHETIC_FALLBACK_KEY}"
                        for header in headers
                    ),
                    f"{scenario} changed the fallback credential",
                )
                diagnostic = result.stdout + result.stderr
                require(
                    SYNTHETIC_KEY not in diagnostic
                    and SYNTHETIC_FALLBACK_KEY not in diagnostic,
                    f"synthetic credential appeared in {scenario} diagnostics",
                )
                return result

            def native_policy_diagnostic_review(
                codex_home: Path,
                native_codex_home: Path,
                status_name: str,
                scenario: str,
                expected_markers: tuple[str, ...],
            ) -> str:
                review_env = env.copy()
                review_env["CODEX_HOME"] = str(codex_home)
                review_env["TEMP"] = str(shared_temp)
                review_env["TMP"] = str(shared_temp)
                review_env.pop("CODEX_API_KEY", None)
                review_env.pop("OPENAI_API_KEY", None)
                status_path = scratch / status_name
                if exec_marker.exists():
                    exec_marker.unlink()
                trace_before = len(
                    trace.read_text(encoding="utf-8").splitlines()
                ) if trace.exists() else 0
                requests_before = len(ProofHandler.authorization_headers)
                native_home_override.write_text(
                    str(native_codex_home), encoding="utf-8",
                )
                try:
                    result = run(
                        [
                            sys.executable,
                            str(helper),
                            "--mode",
                            "branch",
                            "--base",
                            "HEAD~1",
                            "--codex-bin",
                            str(wrapper),
                            "--model",
                            "proof-model",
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
                    native_home_override.unlink(missing_ok=True)
                require(result.returncode != 0, f"disposable {scenario} succeeded")
                require(status_path.is_file(), f"{scenario} status was absent")
                status = json.loads(status_path.read_text(encoding="utf-8"))
                require(
                    status.get("reviewer_exit_code") is not None,
                    f"{scenario} did not start native Codex",
                )
                invocations = [
                    json.loads(line)
                    for line in trace.read_text(encoding="utf-8").splitlines()[
                        trace_before:
                    ]
                ]
                require(
                    not any(
                        entry["args"][-2:] == ["login", "status"]
                        for entry in invocations
                    ),
                    f"{scenario} ran the credential-bearing login probe",
                )
                exec_invocations = [
                    entry for entry in invocations if "exec" in entry["args"]
                ]
                require(
                    len(exec_invocations) == 1,
                    f"{scenario} selected the configured fallback",
                )
                require(
                    not any(
                        "model_provider=\"review_api\"" in argument
                        or "model_provider=review_api" in argument
                        for entry in exec_invocations
                        for argument in entry["args"]
                    ),
                    f"{scenario} projected the configured fallback",
                )
                require(
                    all(
                        entry["probe_homes"] == 0 and entry["probe_auth"] == 0
                        for entry in invocations
                    ),
                    f"{scenario} staged probe credentials",
                )
                require(
                    len(ProofHandler.authorization_headers) == requests_before,
                    f"{scenario} reached an inference endpoint",
                )
                diagnostic = (
                    result.stdout
                    + "\n"
                    + result.stderr
                    + "\n"
                    + json.dumps(status, sort_keys=True)
                )
                diagnostic_lower = diagnostic.lower()
                redacted_diagnostic = (
                    diagnostic[-4000:]
                    + "\ninvocations="
                    + json.dumps(invocations, sort_keys=True)
                ).replace(
                    str(scratch), "<scratch>",
                ).replace(
                    SYNTHETIC_KEY, "<redacted>",
                ).replace(
                    SYNTHETIC_FALLBACK_KEY, "<redacted>",
                )
                print(
                    scenario.replace(" ", "_")
                    + "_diagnostic="
                    + redacted_diagnostic,
                    flush=True,
                )
                require(
                    any(marker in diagnostic_lower for marker in expected_markers),
                    f"{scenario} did not surface the native diagnostic",
                )
                require(
                    SYNTHETIC_KEY not in diagnostic
                    and SYNTHETIC_FALLBACK_KEY not in diagnostic,
                    f"synthetic credential appeared in {scenario} diagnostics",
                )
                return diagnostic

            result = review(source_home, "status.json")
            require(auth_path.read_bytes() == auth_before, "source auth bytes changed")
            require(
                not list(shared_temp.rglob("probe-codex-home/auth.json")),
                "probe credential copy survived review cleanup",
            )
            fallback_token_command = scratch / "fallback-token.cmd"
            fallback_token_command.write_text(
                f"@echo off\r\necho {SYNTHETIC_FALLBACK_KEY}\r\n",
                encoding="utf-8",
            )
            fallback_token_result = run(
                [str(fallback_token_command)], repo, env,
            )
            require(
                fallback_token_result.returncode == 0
                and fallback_token_result.stdout.strip() == SYNTHETIC_FALLBACK_KEY,
                "fallback token command failed",
            )
            fallback_config = "\n".join((
                'model_provider = "review_api"',
                'cli_auth_credentials_store = "file"',
                'forced_login_method = "chatgpt"',
                "",
                "[model_providers.review_api]",
                'name = "AI-1197 legacy fallback"',
                'base_url = "https://api.openai.com/v1"',
                'wire_api = "responses"',
                "requires_openai_auth = false",
                "",
                "[model_providers.review_api.auth]",
                f"command = {json.dumps(str(fallback_token_command))}",
                "",
            ))
            (source_home / "config.toml").write_text(
                fallback_config, encoding="utf-8",
            )
            system_config_without_forced_login = system_config.read_text(
                encoding="utf-8",
            )
            system_config.write_text(
                'forced_login_method = "api"\n'
                + system_config_without_forced_login,
                encoding="utf-8",
            )
            system_requirements.write_text(
                'allowed_login_methods = ["api", "chatgpt"]\n',
                encoding="utf-8",
            )
            rewrite_review_api.write_text("enabled", encoding="utf-8")
            try:
                fallback_review(
                    release_helper,
                    source_home,
                    "release-regular-fallback-status.json",
                    "v0.12.0 regular file fallback",
                    1,
                )
                fallback_review(
                    helper,
                    source_home,
                    "candidate-regular-fallback-status.json",
                    "candidate regular file fallback",
                    0,
                )
            finally:
                rewrite_review_api.unlink(missing_ok=True)
            require(auth_path.read_bytes() == auth_before, "source auth bytes changed")
            require(
                not list(shared_temp.rglob("probe-codex-home/auth.json")),
                "probe credential copy survived review cleanup",
            )
            mismatched_target_home = scratch / "mismatched-target-codex-home"
            mismatched_target_home.mkdir()
            mismatched_target_auth = mismatched_target_home / "auth.json"
            mismatched_target_auth.write_bytes(auth_before)
            mismatched_target_before = mismatched_target_auth.read_bytes()
            mismatched_symlink_home = scratch / "mismatched-symlink-codex-home"
            mismatched_symlink_home.mkdir()
            (mismatched_symlink_home / "config.toml").write_text(
                fallback_config, encoding="utf-8",
            )
            mismatched_symlink_auth = mismatched_symlink_home / "auth.json"
            mismatched_symlink_auth.symlink_to(mismatched_target_auth)
            rewrite_review_api.write_text("enabled", encoding="utf-8")
            try:
                fallback_review(
                    release_helper,
                    mismatched_symlink_home,
                    "release-symlink-fallback-status.json",
                    "v0.12.0 symlinked file fallback",
                    1,
                )
                fallback_review(
                    helper,
                    mismatched_symlink_home,
                    "candidate-symlink-fallback-status.json",
                    "candidate symlinked file fallback",
                    0,
                )
            finally:
                rewrite_review_api.unlink(missing_ok=True)
            require(
                mismatched_symlink_auth.is_symlink(),
                "mismatched auth symlink changed",
            )
            require(
                mismatched_target_auth.read_bytes() == mismatched_target_before,
                "mismatched symlink target changed",
            )
            system_config.write_text(
                system_config_without_forced_login,
                encoding="utf-8",
            )
            workspace_home = scratch / "workspace-conflict-codex-home"
            workspace_home.mkdir()
            workspace_target_home = scratch / "workspace-conflict-target-home"
            workspace_target_home.mkdir()
            workspace_target_auth = workspace_target_home / "auth.json"
            workspace_target_auth.write_bytes(auth_before)
            workspace_auth_before = workspace_target_auth.read_bytes()
            workspace_auth = workspace_home / "auth.json"
            workspace_auth.symlink_to(workspace_target_auth)
            require(
                workspace_auth.is_symlink(),
                "workspace-conflict auth symlink was unavailable",
            )
            (workspace_home / "config.toml").write_text(
                fallback_config.replace(
                    'forced_login_method = "chatgpt"',
                    'forced_login_method = "chatgpt"\n'
                    'forced_chatgpt_workspace_id = "operator-workspace"',
                ),
                encoding="utf-8",
            )
            workspace_native_home = scratch / "workspace-conflict-native-home"
            workspace_native_home.mkdir()
            (workspace_native_home / "auth.json").symlink_to(workspace_target_auth)
            (workspace_native_home / "config.toml").write_text(
                'cli_auth_credentials_store = "file"\n'
                'forced_login_method = "chatgpt"\n'
                'forced_chatgpt_workspace_id = "operator-workspace"\n',
                encoding="utf-8",
            )
            system_requirements.write_text(
                'allowed_login_methods = ["chatgpt"]\n'
                'allowed_chatgpt_workspaces = ["managed-workspace"]\n',
                encoding="utf-8",
            )
            rewrite_review_api.write_text("enabled", encoding="utf-8")
            try:
                workspace_diagnostic = native_policy_diagnostic_review(
                    workspace_home,
                    workspace_native_home,
                    "workspace-conflict-status.json",
                    "workspace-conflict native policy",
                    (
                        "workspace",
                        "login method",
                        "not allowed",
                        "no login",
                        "login is restricted",
                        "forced login",
                        "provider name must not be empty",
                    ),
                )
            finally:
                rewrite_review_api.unlink(missing_ok=True)
            require(
                workspace_auth.is_symlink()
                and workspace_target_auth.read_bytes() == workspace_auth_before,
                "workspace-conflict auth bytes changed",
            )
            non_utf8_home = scratch / "non-utf8-codex-home"
            non_utf8_home.mkdir()
            non_utf8_target_home = scratch / "non-utf8-target-home"
            non_utf8_target_home.mkdir()
            non_utf8_target_auth = non_utf8_target_home / "auth.json"
            non_utf8_target_auth.write_bytes(
                json.dumps({
                    "auth_mode": "apikey",
                    "OPENAI_API_KEY": SYNTHETIC_KEY,
                }).encode("utf-16")
            )
            non_utf8_auth_before = non_utf8_target_auth.read_bytes()
            non_utf8_auth = non_utf8_home / "auth.json"
            non_utf8_auth.symlink_to(non_utf8_target_auth)
            require(
                non_utf8_auth.is_symlink(),
                "non-UTF-8 auth symlink was unavailable",
            )
            (non_utf8_home / "config.toml").write_text(
                fallback_config,
                encoding="utf-8",
            )
            non_utf8_native_home = scratch / "non-utf8-native-home"
            non_utf8_native_home.mkdir()
            (non_utf8_native_home / "auth.json").symlink_to(non_utf8_target_auth)
            (non_utf8_native_home / "config.toml").write_text(
                'cli_auth_credentials_store = "file"\n'
                'forced_login_method = "chatgpt"\n',
                encoding="utf-8",
            )
            system_requirements.write_text(
                'allowed_login_methods = ["chatgpt"]\n',
                encoding="utf-8",
            )
            rewrite_review_api.write_text("enabled", encoding="utf-8")
            try:
                non_utf8_diagnostic = native_policy_diagnostic_review(
                    non_utf8_home,
                    non_utf8_native_home,
                    "non-utf8-status.json",
                    "non-UTF-8 native auth",
                    (
                        "auth.json",
                        "auth file",
                        "failed to read auth",
                        "utf-8",
                        "utf8",
                        "expected value",
                        "provider name must not be empty",
                    ),
                )
            finally:
                rewrite_review_api.unlink(missing_ok=True)
            require(
                non_utf8_auth.is_symlink()
                and non_utf8_target_auth.read_bytes() == non_utf8_auth_before,
                "non-UTF-8 auth bytes changed",
            )
            symlink_target_home = scratch / "symlink-target-codex-home"
            symlink_target_home.mkdir()
            icacls(symlink_target_home, base_env, "/inheritance:r")
            icacls(
                symlink_target_home,
                base_env,
                "/grant:r",
                f"*{user_sid}:(OI)(CI)F",
            )
            symlink_target_auth = symlink_target_home / "auth.json"
            symlink_target_auth.write_text(
                json.dumps({
                    "auth_mode": "chatgpt",
                    "tokens": {
                        "access_token": "synthetic-access-token",
                        "refresh_token": "synthetic-refresh-token",
                        "id_token": "synthetic-id-token",
                    },
                }),
                encoding="utf-8",
            )
            symlink_auth_before = symlink_target_auth.read_bytes()
            helper_module = runpy.run_path(str(helper))
            saved_environment = os.environ.copy()
            try:
                os.environ["CODEX_HOME"] = str(symlink_target_home)
                regular_fixture_probe_eligible = helper_module[
                    "codex_login_probe_is_local_only"
                ](
                    repo,
                    policy=helper_module["CodexSystemAuthPolicy"](True, False),
                    env={"CODEX_HOME": str(symlink_target_home)},
                    auth_flags=("-c", 'cli_auth_credentials_store="file"'),
                )
            finally:
                os.environ.clear()
                os.environ.update(saved_environment)
            require(
                regular_fixture_probe_eligible,
                "regular ChatGPT fixture was not probe-eligible",
            )
            symlink_home = scratch / "symlink-codex-home"
            symlink_home.mkdir()
            icacls(symlink_home, base_env, "/inheritance:r")
            icacls(
                symlink_home,
                base_env,
                "/grant:r",
                f"*{user_sid}:(OI)(CI)F",
            )
            symlink_auth = symlink_home / "auth.json"
            symlink_auth.symlink_to(symlink_target_auth)
            require(symlink_auth.is_symlink(), "existing file account symlink was unavailable")
            symlink_result = review(
                symlink_home,
                "symlink-status.json",
                expect_endpoint=False,
            )
            require(symlink_auth.is_symlink(), "existing file account symlink changed")
            require(
                symlink_target_auth.read_bytes() == symlink_auth_before,
                "symlink target auth bytes changed",
            )
            diagnostic = (result.stdout + result.stderr)[-3000:].replace(
                SYNTHETIC_KEY, "<redacted>",
            ).replace(str(scratch), "<scratch>") + (
                symlink_result.stdout + symlink_result.stderr
            )[-3000:].replace(SYNTHETIC_KEY, "<redacted>").replace(
                str(scratch), "<scratch>",
            )
            require(SYNTHETIC_KEY not in diagnostic, "synthetic key appeared in diagnostics")
            print("python_version=" + ".".join(map(str, expected_version)))
            print("codex_version=0.164.0")
            print("shared_users_acl_inherited=true")
            print("probe_auth_staged=false")
            print("native_exec_started=true")
            print("pre_exec_requests=0")
            print("source_auth_unchanged=true")
            print("symlink_native_exec=true")
            print("symlink_regular_fixture_probe_eligible=true")
            print("symlink_auth_unchanged=true")
            print("endpoint_received=true")
            print("release_regular_fallback=true")
            print("candidate_regular_fallback=true")
            print("release_symlink_fallback=true")
            print("candidate_symlink_fallback=true")
            print("ordinary_system_api_default_overridden=true")
            print("fallback_pre_exec_requests=0")
            print("fallback_endpoint_credential_verified=true")
            print("runtime_link_denial_applied=true")
            print("mismatched_symlink_unchanged=true")
            print("workspace_conflict_native_diagnostic=true")
            print("workspace_conflict_fallback_selected=false")
            print("workspace_conflict_auth_bytes_unchanged=true")
            print("non_utf8_native_diagnostic=true")
            print("non_utf8_fallback_selected=false")
            print("non_utf8_auth_bytes_unchanged=true")
            print(
                "policy_diagnostic_bytes="
                + str(len(workspace_diagnostic) + len(non_utf8_diagnostic))
            )
    finally:
        server.shutdown()
        server.server_close()
        if system_requirements.exists():
            system_requirements.unlink()
        if system_config.exists():
            system_config.unlink()
        if created_system_root and system_root.exists():
            system_root.rmdir()


if __name__ == "__main__":
    main()
