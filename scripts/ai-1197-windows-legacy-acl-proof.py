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
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
SYNTHETIC_KEY = "synthetic-ai-1197-py311-proof"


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
            wrapper_script = scratch / "codex-wrapper.py"
            wrapper_script.write_text(
                "\n".join((
                    "import json",
                    "from pathlib import Path",
                    "import subprocess",
                    "import sys",
                    f"codex = {json.dumps(codex)}",
                    f"shared_temp = Path({json.dumps(str(shared_temp))})",
                    f"trace = Path({json.dumps(str(trace))})",
                    f"exec_marker = Path({json.dumps(str(exec_marker))})",
                    "arguments = list(sys.argv[1:])",
                    "probe_homes = list(shared_temp.rglob('probe-codex-home'))",
                    "probe_auth = list(shared_temp.rglob('probe-codex-home/auth.json'))",
                    "with trace.open('a', encoding='utf-8') as output:",
                    "    output.write(json.dumps({'args': arguments, 'probe_homes': len(probe_homes), 'probe_auth': len(probe_auth)}) + '\\n')",
                    "if 'exec' in arguments:",
                    "    exec_marker.write_text('started', encoding='utf-8')",
                    "result = subprocess.run([codex, *arguments], stdin=sys.stdin.buffer, stdout=sys.stdout.buffer, stderr=sys.stderr.buffer, check=False)",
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

            result = review(source_home, "status.json")
            require(auth_path.read_bytes() == auth_before, "source auth bytes changed")
            require(
                not list(shared_temp.rglob("probe-codex-home/auth.json")),
                "probe credential copy survived review cleanup",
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
    finally:
        server.shutdown()
        server.server_close()
        if system_config.exists():
            system_config.unlink()
        if created_system_root and system_root.exists():
            system_root.rmdir()


if __name__ == "__main__":
    main()
