#!/usr/bin/env python3
from __future__ import annotations

import http.server
import base64
import hashlib
import json
import os
import runpy
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
SYNTHETIC_KEY = "synthetic-ai-1197-proof"
SYNTHETIC_FILE_KEY = "synthetic-ai-1197-file-proof"
SYNTHETIC_PAT = "synthetic-ai-1197-pat-proof"
SYNTHETIC_API_KEY = "synthetic-ai-1197-api-proof"
SYNTHETIC_FALLBACK_KEY = "synthetic-ai-1197-fallback-proof"
ENV_KEY = "OpenAI_Api_Key"
RELEASE_COMMIT = "f81a09ec6fc064dbdd8e3fd0da4f95efd0578857"


class ProofHandler(http.server.BaseHTTPRequestHandler):
    requests: list[tuple[str, bool]] = []
    request_methods: list[str] = []
    authorization_headers: list[str | None] = []
    exec_marker: Path | None = None
    requests_before_exec: list[bool] = []

    def do_POST(self) -> None:
        self.request_methods.append("POST")
        length = int(self.headers.get("Content-Length", "0"))
        self.rfile.read(length)
        authorization = self.headers.get("Authorization")
        self.authorization_headers.append(authorization)
        if self.exec_marker is not None:
            self.requests_before_exec.append(not self.exec_marker.exists())
        self.requests.append((
            self.path,
            authorization in {
                f"Bearer {SYNTHETIC_KEY}",
                f"Bearer {SYNTHETIC_FILE_KEY}",
                f"Bearer {SYNTHETIC_API_KEY}",
                f"Bearer {SYNTHETIC_FALLBACK_KEY}",
            },
        ))
        body = b'{"error":{"message":"intentional disposable proof response"}}'
        self.send_response(500)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        self.request_methods.append("GET")
        authorization = self.headers.get("Authorization")
        self.authorization_headers.append(authorization)
        if self.exec_marker is not None:
            self.requests_before_exec.append(not self.exec_marker.exists())
        self.requests.append((self.path, authorization == f"Bearer {SYNTHETIC_PAT}"))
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


def tree_snapshot(root: Path) -> tuple[list[str], dict[str, bytes]]:
    paths = sorted(
        path.relative_to(root).as_posix()
        for path in root.rglob("*")
    )
    files = {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file()
    }
    return paths, files


def synthetic_jwt(payload: dict[str, object]) -> str:
    def encoded(value: dict[str, object]) -> str:
        return base64.urlsafe_b64encode(
            json.dumps(value, separators=(",", ":")).encode("utf-8")
        ).rstrip(b"=").decode("ascii")

    return ".".join((encoded({"alg": "none", "typ": "JWT"}), encoded(payload), "c2ln"))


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
    system_config_path = requirements_path.with_name("config.toml")
    require(not requirements_path.exists(), "hosted runner already has managed requirements")
    require(not system_config_path.exists(), "hosted runner already has system Codex config")
    requirements_path.parent.mkdir(parents=True, exist_ok=True)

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

        invocation_trace = scratch / "signed-out-invocations.jsonl"
        keyring_exec_marker = scratch / "system-keyring-exec-started"
        force_login_success = scratch / "force-login-success"
        force_login_missing = scratch / "force-login-missing"
        rewrite_review_api = scratch / "rewrite-review-api"
        rewrite_openai_api = scratch / "rewrite-openai-api"
        exec_auth_trace = scratch / "exec-auth-sha256.jsonl"
        guard_delete_probe = scratch / "guard-delete-probe"
        guard_delete_result = scratch / "guard-delete-result"
        wrapper_script = scratch / "codex-proof-wrapper.py"
        wrapper_script.write_text(
            "\n".join((
                "import json",
                "import hashlib",
                "import os",
                "from pathlib import Path",
                "import subprocess",
                "import sys",
                "import time",
                f"codex = {json.dumps(codex)}",
                f"trace = Path({json.dumps(str(invocation_trace))})",
                f"keyring_exec_marker = Path({json.dumps(str(keyring_exec_marker))})",
                f"force_login_success = Path({json.dumps(str(force_login_success))})",
                f"force_login_missing = Path({json.dumps(str(force_login_missing))})",
                f"rewrite_review_api = Path({json.dumps(str(rewrite_review_api))})",
                f"rewrite_openai_api = Path({json.dumps(str(rewrite_openai_api))})",
                f"exec_auth_trace = Path({json.dumps(str(exec_auth_trace))})",
                f"guard_delete_probe = Path({json.dumps(str(guard_delete_probe))})",
                f"guard_delete_result = Path({json.dumps(str(guard_delete_result))})",
                f"authapi = {json.dumps(f'http://127.0.0.1:{port}')}",
                f"local_review_api = {json.dumps('model_providers.review_api.base_url=' + json.dumps(f'http://127.0.0.1:{port}/v1'))}",
                f"local_openai_api = {json.dumps('openai_base_url=' + json.dumps(f'http://127.0.0.1:{port}/v1'))}",
                f"local_chatgpt_api = {json.dumps('chatgpt_base_url=' + json.dumps(f'http://127.0.0.1:{port}'))}",
                "with trace.open('a', encoding='utf-8') as output:",
                "    output.write(json.dumps(sys.argv[1:]) + '\\n')",
                "if 'exec' in sys.argv[1:]:",
                "    keyring_exec_marker.write_text('started', encoding='utf-8')",
                "    auth_path = Path(os.environ['CODEX_HOME']) / 'auth.json'",
                "    auth_sha = hashlib.sha256(auth_path.read_bytes()).hexdigest() if auth_path.is_file() else None",
                "    with exec_auth_trace.open('a', encoding='utf-8') as output:",
                "        output.write(json.dumps(auth_sha) + '\\n')",
                "    if guard_delete_probe.exists():",
                "        try:",
                "            auth_path.unlink()",
                "        except OSError as exc:",
                "            guard_delete_result.write_text(str(getattr(exc, 'winerror', None)), encoding='utf-8')",
                "        else:",
                "            guard_delete_result.write_text('deleted', encoding='utf-8')",
                "if sys.argv[-2:] == ['login', 'status'] and force_login_success.exists():",
                "    time.sleep(1)",
                "    print('Logged in using ChatGPT')",
                "    raise SystemExit(0)",
                "if sys.argv[-2:] == ['login', 'status'] and force_login_missing.exists():",
                "    time.sleep(1)",
                "    print('Not logged in', file=sys.stderr)",
                "    raise SystemExit(1)",
                "environment = os.environ.copy()",
                "if sys.argv[-2:] == ['login', 'status']:",
                "    environment['CODEX_AUTHAPI_BASE_URL'] = authapi",
                "arguments = list(sys.argv[1:])",
                "if rewrite_review_api.exists() and 'exec' in arguments:",
                "    arguments = [local_review_api if argument.startswith('model_providers.review_api.base_url=') else argument for argument in arguments]",
                "    arguments[:0] = ['-c', 'model_providers.review_api.request_max_retries=0', '-c', 'model_providers.review_api.stream_max_retries=0']",
                "if rewrite_openai_api.exists() and 'exec' in arguments:",
                "    arguments[:0] = ['-c', local_openai_api, '-c', local_chatgpt_api, '-c', 'model_providers.openai.request_max_retries=0', '-c', 'model_providers.openai.stream_max_retries=0']",
                "result = subprocess.run([codex, *arguments], stdin=sys.stdin.buffer, "
                "stdout=sys.stdout.buffer, stderr=sys.stderr.buffer, env=environment, check=False)",
                "raise SystemExit(result.returncode)",
                "",
            )),
            encoding="utf-8",
        )
        wrapper = scratch / "codex-proof-wrapper.cmd"
        wrapper.write_text(
            f'@echo off\r\n"{sys.executable}" "{wrapper_script}" %*\r\n',
            encoding="utf-8",
        )
        fallback_token_command = scratch / "fallback-token.cmd"
        fallback_token_command.write_text(
            f"@echo off\r\necho {SYNTHETIC_FALLBACK_KEY}\r\n",
            encoding="utf-8",
        )
        require(
            os.access(fallback_token_command, os.X_OK),
            "fallback token command was not executable",
        )
        fallback_token_result = run(
            [str(fallback_token_command)], repo, env,
        )
        require(
            fallback_token_result.returncode == 0
            and fallback_token_result.stdout.strip() == SYNTHETIC_FALLBACK_KEY,
            "fallback token command did not return its token",
        )
        signed_out_env = env.copy()
        signed_out_env.pop("OPENAI_API_KEY", None)
        signed_out_env.pop("CODEX_API_KEY", None)
        signed_out_status_path = scratch / "signed-out-status.json"
        signed_out_command = list(helper_command)
        signed_out_command[signed_out_command.index(codex)] = str(wrapper)
        signed_out_command.extend(["--status-output", str(signed_out_status_path)])
        signed_out = run(signed_out_command, repo, signed_out_env)
        require(signed_out.returncode == 1, "signed-out candidate did not stop")
        require(signed_out_status_path.is_file(), "signed-out candidate status was absent")
        signed_out_status = json.loads(signed_out_status_path.read_text(encoding="utf-8"))
        require(signed_out_status.get("status") == "reviewer_unavailable", "signed-out status changed")
        require(signed_out_status.get("reviewer_exit_code") is None, "signed-out reviewer launched")
        require(signed_out_status.get("report_produced") is False, "signed-out report was produced")
        signed_out_invocations = [
            json.loads(line)
            for line in invocation_trace.read_text(encoding="utf-8").splitlines()
        ]
        require(
            not any("exec" in invocation for invocation in signed_out_invocations),
            "signed-out candidate launched codex exec",
        )

        pat_home = scratch / "pat-codex-home"
        pat_home.mkdir()
        (pat_home / "auth.json").write_text(json.dumps({
            "auth_mode": "personalAccessToken",
            "personal_access_token": SYNTHETIC_PAT,
        }), encoding="utf-8")
        (pat_home / "config.toml").write_text(
            'cli_auth_credentials_store = "file"\n', encoding="utf-8",
        )
        cache_marker = pat_home / "cache" / "marker"
        cache_marker.parent.mkdir()
        cache_marker.write_text("unchanged", encoding="utf-8")
        pat_env = signed_out_env.copy()
        pat_env["CODEX_HOME"] = str(pat_home)
        pat_before = tree_snapshot(pat_home)
        requests_before_pat = len(ProofHandler.requests)
        methods_before_pat = len(ProofHandler.request_methods)
        invocations_before_pat = len(signed_out_invocations)
        helper_module = runpy.run_path(str(helper))

        class StopAfterPreflight(Exception):
            pass

        def stop_after_preflight(*_args: object, **_kwargs: object) -> list[str]:
            raise StopAfterPreflight

        helper_module["run_codex"].__globals__["codex_command"] = stop_after_preflight
        old_argv = sys.argv
        old_environment = os.environ.copy()
        try:
            os.environ.clear()
            os.environ.update(pat_env)
            sys.argv = [
                str(helper), "--mode", "branch", "--base", "HEAD~1",
                "--codex-bin", str(wrapper), "--model", "proof-model",
                "--codex-no-fallback", "--engine-timeout-seconds", "20",
                "--no-web-search",
            ]
            reviewer = helper_module["reviewer_args"](helper_module["parse_args"]())[0]
            try:
                helper_module["run_codex"](reviewer, repo, "preflight proof")
            except StopAfterPreflight:
                pass
            else:
                raise RuntimeError("PAT proof did not reach the reviewer boundary")
        finally:
            sys.argv = old_argv
            os.environ.clear()
            os.environ.update(old_environment)
        require(
            len(ProofHandler.requests) == requests_before_pat,
            "PAT endpoint received a credential-bearing preflight request",
        )
        require(
            len(ProofHandler.request_methods) == methods_before_pat,
            "PAT preflight made an HTTP request",
        )
        pat_invocations = [
            json.loads(line)
            for line in invocation_trace.read_text(encoding="utf-8").splitlines()
        ][invocations_before_pat:]
        require(
            not any(invocation[-2:] == ["login", "status"] for invocation in pat_invocations),
            "PAT preflight invoked native login status",
        )
        require(tree_snapshot(pat_home) == pat_before, "PAT account or cache changed")

        system_config_path.write_text(
            'cli_auth_credentials_store = "keyring"\n'
            "[features]\n"
            "secret_auth_storage = false\n",
            encoding="utf-8",
        )
        system_keyring_home = scratch / "system-keyring-codex-home"
        system_keyring_home.mkdir()
        system_keyring_env = signed_out_env.copy()
        system_keyring_env["CODEX_HOME"] = str(system_keyring_home)
        system_keyring_env["CODEX_AUTHAPI_BASE_URL"] = f"http://127.0.0.1:{port}"
        seeded_system_keyring = run(
            [codex, "login", "--with-api-key"],
            repo,
            system_keyring_env,
            input_text=SYNTHETIC_PAT,
        )
        require(seeded_system_keyring.returncode == 0, "system keyring could not be seeded")
        require(
            not (system_keyring_home / "auth.json").exists(),
            "system keyring proof created a file account",
        )
        system_keyring_status = run(
            [codex, "login", "status"], repo, system_keyring_env,
        )
        require(system_keyring_status.returncode == 0, "system keyring account was unavailable")
        system_keyring_requests_before = len(ProofHandler.requests)
        system_keyring_methods_before = len(ProofHandler.request_methods)
        system_keyring_invocations_before = len([
            line for line in invocation_trace.read_text(encoding="utf-8").splitlines()
        ])
        old_argv = sys.argv
        old_environment = os.environ.copy()
        try:
            os.environ.clear()
            os.environ.update(system_keyring_env)
            sys.argv = [
                str(helper), "--mode", "branch", "--base", "HEAD~1",
                "--codex-bin", str(wrapper), "--model", "proof-model",
                "--codex-no-fallback", "--engine-timeout-seconds", "20",
                "--no-web-search",
            ]
            reviewer = helper_module["reviewer_args"](helper_module["parse_args"]())[0]
            try:
                helper_module["run_codex"](reviewer, repo, "system keyring proof")
            except StopAfterPreflight:
                pass
            else:
                raise RuntimeError("system keyring proof did not reach the reviewer boundary")
        finally:
            sys.argv = old_argv
            os.environ.clear()
            os.environ.update(old_environment)
        require(
            len(ProofHandler.requests) == system_keyring_requests_before,
            "system keyring preflight made a credential-bearing request",
        )
        require(
            len(ProofHandler.request_methods) == system_keyring_methods_before,
            "system keyring preflight made an HTTP request",
        )
        system_keyring_invocations = [
            json.loads(line)
            for line in invocation_trace.read_text(encoding="utf-8").splitlines()
        ][system_keyring_invocations_before:]
        require(
            not any(
                invocation[-2:] == ["login", "status"]
                for invocation in system_keyring_invocations
            ),
            "system keyring preflight invoked native login status",
        )
        system_keyring_exec_status_path = scratch / "system-keyring-exec-status.json"
        system_keyring_exec_command = list(helper_command)
        system_keyring_exec_command[system_keyring_exec_command.index(codex)] = str(wrapper)
        system_keyring_exec_command.extend([
            "--status-output", str(system_keyring_exec_status_path),
        ])
        system_keyring_exec_invocations_before = len([
            line for line in invocation_trace.read_text(encoding="utf-8").splitlines()
        ])
        ProofHandler.exec_marker = keyring_exec_marker
        ProofHandler.requests_before_exec.clear()
        try:
            system_keyring_exec = run(
                system_keyring_exec_command, repo, system_keyring_env,
            )
        finally:
            ProofHandler.exec_marker = None
        require(
            system_keyring_exec.returncode != 0,
            "disposable system keyring review unexpectedly succeeded",
        )
        if not system_keyring_exec_status_path.is_file():
            diagnostic = "\n".join((
                system_keyring_exec.stdout,
                system_keyring_exec.stderr,
            ))[-8000:]
            require(
                SYNTHETIC_PAT not in diagnostic,
                "synthetic key appeared in system keyring diagnostic",
            )
            print(
                "system_keyring_missing_status_diagnostic="
                + diagnostic.replace(str(scratch), "<scratch>")
            )
        require(
            system_keyring_exec_status_path.is_file(),
            "system keyring reviewer status was absent",
        )
        system_keyring_exec_status = json.loads(
            system_keyring_exec_status_path.read_text(encoding="utf-8")
        )
        require(
            system_keyring_exec_status.get("reviewer_exit_code") is not None,
            "system keyring reviewer did not launch",
        )
        system_keyring_exec_invocations = [
            json.loads(line)
            for line in invocation_trace.read_text(encoding="utf-8").splitlines()
        ][system_keyring_exec_invocations_before:]
        require(
            any("exec" in invocation for invocation in system_keyring_exec_invocations),
            "system keyring review did not reach codex exec",
        )
        require(
            not any(
                invocation[-2:] == ["login", "status"]
                for invocation in system_keyring_exec_invocations
            ),
            "system keyring review invoked native login status",
        )
        require(
            not any(ProofHandler.requests_before_exec),
            "system keyring credential request occurred before codex exec",
        )
        logged_out = run([codex, "logout"], repo, system_keyring_env)
        require(logged_out.returncode == 0, "system keyring cleanup failed")
        system_config_path.unlink()

        project_root = scratch / "trusted-project"
        project_root.mkdir()
        (project_root / ".ai1197-root").write_text("", encoding="utf-8")
        project_config_dir = project_root / ".codex"
        project_config_dir.mkdir()
        (project_config_dir / "config.toml").write_text(
            'cli_auth_credentials_store = "keyring"\n', encoding="utf-8",
        )
        project_repo = project_root / "repo"
        project_repo.mkdir()
        project_keyring_home = scratch / "project-keyring-codex-home"
        project_keyring_home.mkdir()
        (project_keyring_home / "config.toml").write_text(
            'project_root_markers = [".ai1197-root"]\n'
            f'openai_base_url = "http://127.0.0.1:{port}/v1"\n'
            "[features]\n"
            "secret_auth_storage = false\n"
            f"[projects.{json.dumps(str(project_root.resolve()))}]\n"
            'trust_level = "trusted"\n',
            encoding="utf-8",
        )
        project_keyring_env = signed_out_env.copy()
        project_keyring_env.update({
            "CODEX_HOME": str(project_keyring_home),
            "CODEX_AUTHAPI_BASE_URL": f"http://127.0.0.1:{port}",
            "CODEX_API_KEY": SYNTHETIC_KEY,
            "TEMP": str(project_root),
            "TMP": str(project_root),
            "TMPDIR": str(project_root),
        })
        for command in (
            ["git", "init", "-b", "main"],
            ["git", "config", "user.name", "AI-1197 Proof"],
            ["git", "config", "user.email", "proof@invalid.example"],
        ):
            result = run(command, project_repo, project_keyring_env)
            require(result.returncode == 0, "trusted project Git setup failed")
        (project_repo / "proof.txt").write_text("before\n", encoding="utf-8")
        require(
            run(["git", "add", "proof.txt"], project_repo, project_keyring_env).returncode == 0,
            "trusted project Git add failed",
        )
        require(
            run(["git", "commit", "-m", "before"], project_repo, project_keyring_env).returncode == 0,
            "trusted project first commit failed",
        )
        (project_repo / "proof.txt").write_text("after\n", encoding="utf-8")
        require(
            run(["git", "add", "proof.txt"], project_repo, project_keyring_env).returncode == 0,
            "trusted project second Git add failed",
        )
        require(
            run(["git", "commit", "-m", "after"], project_repo, project_keyring_env).returncode == 0,
            "trusted project second commit failed",
        )
        seeded_project_keyring = run(
            [
                codex,
                "-c",
                'cli_auth_credentials_store="keyring"',
                "login",
                "--with-api-key",
            ],
            project_root,
            project_keyring_env,
            input_text=SYNTHETIC_PAT,
        )
        require(
            seeded_project_keyring.returncode == 0,
            "trusted project keyring account could not be seeded",
        )
        require(
            not (project_keyring_home / "auth.json").exists(),
            "trusted project keyring proof created file auth",
        )
        project_keyring_status = run(
            [codex, "login", "status"], project_root, project_keyring_env,
        )
        require(
            project_keyring_status.returncode == 0,
            "trusted project did not select the keyring account",
        )
        if keyring_exec_marker.exists():
            keyring_exec_marker.unlink()
        project_status_path = scratch / "project-keyring-status.json"
        project_command = list(helper_command)
        project_command[project_command.index(codex)] = str(wrapper)
        project_command.extend(["--status-output", str(project_status_path)])
        project_trace_before = len(
            invocation_trace.read_text(encoding="utf-8").splitlines()
        )
        ProofHandler.exec_marker = keyring_exec_marker
        ProofHandler.requests_before_exec.clear()
        try:
            project_result = run(
                project_command, project_repo, project_keyring_env,
            )
        finally:
            ProofHandler.exec_marker = None
        require(
            project_result.returncode != 0,
            "trusted project disposable review unexpectedly succeeded",
        )
        require(
            project_status_path.is_file(),
            "trusted project reviewer status was absent",
        )
        project_status = json.loads(
            project_status_path.read_text(encoding="utf-8")
        )
        require(
            project_status.get("reviewer_exit_code") is not None,
            "trusted project reviewer did not launch",
        )
        project_invocations = [
            json.loads(line)
            for line in invocation_trace.read_text(encoding="utf-8").splitlines()
        ][project_trace_before:]
        require(
            sum(
                invocation[-2:] == ["login", "status"]
                for invocation in project_invocations
            ) == 1,
            "trusted project changed the bounded login probe",
        )
        require(
            any("exec" in invocation for invocation in project_invocations),
            "trusted project review did not reach codex exec",
        )
        require(
            not any(ProofHandler.requests_before_exec),
            "trusted project keyring made an authenticated request before codex exec",
        )
        project_diagnostic = project_result.stdout + project_result.stderr
        require(
            SYNTHETIC_PAT not in project_diagnostic,
            "trusted project keyring credential appeared in diagnostics",
        )
        project_logged_out = run(
            [
                codex,
                "-c",
                'cli_auth_credentials_store="keyring"',
                "logout",
            ],
            project_root,
            project_keyring_env,
        )
        require(
            project_logged_out.returncode == 0,
            "trusted project keyring cleanup failed",
        )

        (project_config_dir / "config.toml").write_text(
            'forced_login_method = "api"\n', encoding="utf-8",
        )
        project_chatgpt_home = scratch / "project-chatgpt-codex-home"
        project_chatgpt_home.mkdir()
        project_chatgpt_auth = {
            "auth_mode": "chatgpt",
            "tokens": {
                "id_token": synthetic_jwt({
                    "exp": 4_102_444_800,
                    "https://api.openai.com/auth": {
                        "chatgpt_plan_type": "pro",
                        "chatgpt_user_id": "synthetic-user",
                        "chatgpt_account_id": "synthetic-account",
                    },
                }),
                "access_token": synthetic_jwt({"exp": 4_102_444_800}),
                "refresh_token": "synthetic-refresh-token",
                "account_id": "synthetic-account",
            },
            "last_refresh": "2099-12-31T00:00:00Z",
        }
        project_chatgpt_auth_path = project_chatgpt_home / "auth.json"
        project_chatgpt_auth_path.write_text(
            json.dumps(project_chatgpt_auth, separators=(",", ":")),
            encoding="utf-8",
        )
        project_chatgpt_auth_before = project_chatgpt_auth_path.read_bytes()
        (project_chatgpt_home / "config.toml").write_text(
            'cli_auth_credentials_store = "file"\n'
            'project_root_markers = [".ai1197-root"]\n'
            f'[projects.{json.dumps(str(project_root.resolve()))}]\n'
            'trust_level = "trusted"\n',
            encoding="utf-8",
        )
        project_chatgpt_env = signed_out_env.copy()
        project_chatgpt_env.update({
            "CODEX_HOME": str(project_chatgpt_home),
            "TEMP": str(project_root),
            "TMP": str(project_root),
            "TMPDIR": str(project_root),
        })
        direct_project_chatgpt = run(
            [codex, "login", "status"], project_repo, project_chatgpt_env,
        )
        direct_project_lines = [
            line.strip()
            for line in (
                direct_project_chatgpt.stdout + "\n" + direct_project_chatgpt.stderr
            ).splitlines()
            if line.strip()
        ]
        require(
            direct_project_chatgpt.returncode == 1
            and direct_project_lines == ["Not logged in"],
            "trusted project did not apply its API-only login setting",
        )

        def project_chatgpt_review(
            helper_path: Path,
            status_path: Path,
            scenario: str,
        ) -> str:
            trace_before = len(invocation_trace.read_text(encoding="utf-8").splitlines())
            auth_trace_before = len(
                exec_auth_trace.read_text(encoding="utf-8").splitlines()
            ) if exec_auth_trace.exists() else 0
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
                    "gpt-5.3-codex",
                    "--codex-no-fallback",
                    "--engine-timeout-seconds",
                    "20",
                    "--status-output",
                    str(status_path),
                    "--no-web-search",
                ],
                project_repo,
                project_chatgpt_env,
            )
            require(result.returncode != 0, f"disposable {scenario} unexpectedly succeeded")
            require(status_path.is_file(), f"{scenario} status was absent")
            status = json.loads(status_path.read_text(encoding="utf-8"))
            require(
                status.get("reviewer_exit_code") is not None,
                f"{scenario} did not start codex exec",
            )
            invocations = [
                json.loads(line)
                for line in invocation_trace.read_text(encoding="utf-8").splitlines()[trace_before:]
            ]
            require(any("exec" in invocation for invocation in invocations), f"{scenario} missed exec")
            auth_shas = [
                json.loads(line)
                for line in exec_auth_trace.read_text(encoding="utf-8").splitlines()[auth_trace_before:]
            ]
            require(len(auth_shas) == 1 and isinstance(auth_shas[0], str), f"{scenario} account was absent")
            diagnostic = result.stdout + result.stderr
            require(
                "synthetic-refresh-token" not in diagnostic,
                f"synthetic ChatGPT credential appeared in {scenario} diagnostics",
            )
            return auth_shas[0]

        rewrite_openai_api.write_text("enabled", encoding="utf-8")
        try:
            release_project_chatgpt_sha = project_chatgpt_review(
                release_helper,
                scratch / "release-project-chatgpt-status.json",
                "v0.12.0 trusted-project ChatGPT review",
            )
            candidate_project_chatgpt_sha = project_chatgpt_review(
                helper,
                scratch / "candidate-project-chatgpt-status.json",
                "candidate trusted-project ChatGPT review",
            )
        finally:
            rewrite_openai_api.unlink(missing_ok=True)
        expected_project_chatgpt_sha = hashlib.sha256(project_chatgpt_auth_before).hexdigest()
        require(
            release_project_chatgpt_sha == expected_project_chatgpt_sha
            and candidate_project_chatgpt_sha == expected_project_chatgpt_sha,
            "trusted-project ChatGPT account changed across the upgrade",
        )
        require(
            project_chatgpt_auth_path.read_bytes() == project_chatgpt_auth_before,
            "trusted-project ChatGPT auth bytes changed",
        )

        system_config_path.write_text(
            'forced_login_method = "chatgpt"\n'
            f'openai_base_url = "http://127.0.0.1:{port}/v1"\n',
            encoding="utf-8",
        )
        api_home = scratch / "api-codex-home"
        api_home.mkdir()
        (api_home / "config.toml").write_text(
            'cli_auth_credentials_store = "file"\n'
            'forced_login_method = "api"\n',
            encoding="utf-8",
        )
        api_env = signed_out_env.copy()
        api_env["CODEX_HOME"] = str(api_home)
        api_env["CODEX_API_KEY"] = SYNTHETIC_API_KEY
        api_status_path = scratch / "api-override-status.json"
        api_requests_before = len(ProofHandler.requests)
        api_methods_before = len(ProofHandler.request_methods)
        api_result = run(
            [*helper_command, "--status-output", str(api_status_path)],
            repo,
            api_env,
        )
        require(api_result.returncode != 0, "disposable API override review unexpectedly succeeded")
        require(api_status_path.is_file(), "API override review status was absent")
        api_status = json.loads(api_status_path.read_text(encoding="utf-8"))
        require(api_status.get("reviewer_exit_code") is not None, "API override reviewer did not launch")
        api_requests = ProofHandler.requests[api_requests_before:]
        api_methods = ProofHandler.request_methods[api_methods_before:]
        require(api_requests, "API override reviewer did not reach the endpoint")
        require(
            any(
                method == "POST" and valid
                for method, (_path, valid) in zip(api_methods, api_requests, strict=True)
            ),
            "API override did not use the synthetic key",
        )
        require(
            SYNTHETIC_API_KEY not in api_result.stdout + api_result.stderr,
            "synthetic API key appeared in diagnostics",
        )
        default_chatgpt_home = scratch / "default-chatgpt-codex-home"
        default_chatgpt_home.mkdir()
        (default_chatgpt_home / "config.toml").write_text(
            'cli_auth_credentials_store = "file"\n', encoding="utf-8",
        )
        default_chatgpt_env = signed_out_env.copy()
        default_chatgpt_env.update({
            "CODEX_HOME": str(default_chatgpt_home),
            "CODEX_API_KEY": SYNTHETIC_API_KEY,
        })
        default_chatgpt_status_path = scratch / "default-chatgpt-status.json"
        default_chatgpt_trace_before = len(
            invocation_trace.read_text(encoding="utf-8").splitlines()
        )
        default_chatgpt_requests_before = len(ProofHandler.requests)
        default_chatgpt_command = list(helper_command)
        default_chatgpt_command[default_chatgpt_command.index(codex)] = str(wrapper)
        default_chatgpt_command.extend([
            "--status-output", str(default_chatgpt_status_path),
        ])
        default_chatgpt_result = run(
            default_chatgpt_command, repo, default_chatgpt_env,
        )
        require(default_chatgpt_result.returncode == 1, "system ChatGPT default did not stop")
        require(default_chatgpt_status_path.is_file(), "system ChatGPT default status was absent")
        default_chatgpt_status = json.loads(
            default_chatgpt_status_path.read_text(encoding="utf-8")
        )
        require(
            default_chatgpt_status.get("status") == "reviewer_unavailable"
            and default_chatgpt_status.get("reviewer_exit_code") is None,
            "system ChatGPT default launched the reviewer",
        )
        default_chatgpt_invocations = [
            json.loads(line)
            for line in invocation_trace.read_text(encoding="utf-8").splitlines()[
                default_chatgpt_trace_before:
            ]
        ]
        require(
            sum(
                invocation[-2:] == ["login", "status"]
                for invocation in default_chatgpt_invocations
            ) == 1,
            "system ChatGPT default changed the bounded login probe",
        )
        require(
            not any("exec" in invocation for invocation in default_chatgpt_invocations),
            "system ChatGPT default reached codex exec",
        )
        require(
            len(ProofHandler.requests) == default_chatgpt_requests_before,
            "system ChatGPT default made an HTTP request before refusal",
        )
        require(
            SYNTHETIC_API_KEY not in default_chatgpt_result.stdout + default_chatgpt_result.stderr,
            "system ChatGPT default key appeared in diagnostics",
        )
        system_config_path.unlink()

        requirements_path.write_text(
            'allowed_login_methods = ["api", "chatgpt"]\n'
            'forced_login_method = "chatgpt"\n',
            encoding="utf-8",
        )
        ignored_requirement_home = scratch / "ignored-requirement-codex-home"
        ignored_requirement_home.mkdir()
        ignored_requirement_target = scratch / "ignored-requirement-auth.json"
        (ignored_requirement_home / "config.toml").write_text(
            "\n".join((
                'model_provider = "review_api"',
                'cli_auth_credentials_store = "file"',
                "",
                "[model_providers.review_api]",
                'name = "AI-1197 ignored requirement fallback"',
                'base_url = "https://api.openai.com/v1"',
                'wire_api = "responses"',
                "requires_openai_auth = false",
                "",
                "[model_providers.review_api.auth]",
                f"command = {json.dumps(str(fallback_token_command))}",
                "",
            )),
            encoding="utf-8",
        )
        ignored_requirement_env = signed_out_env.copy()
        ignored_requirement_env["CODEX_HOME"] = str(ignored_requirement_home)
        ignored_requirement_seed = run(
            [
                codex,
                "-c",
                'cli_auth_credentials_store="file"',
                "login",
                "--with-api-key",
            ],
            repo,
            ignored_requirement_env,
            input_text=SYNTHETIC_FILE_KEY,
        )
        require(
            ignored_requirement_seed.returncode == 0,
            "ignored-requirement file API login could not be seeded",
        )
        ignored_requirement_auth = ignored_requirement_home / "auth.json"
        ignored_requirement_auth.replace(ignored_requirement_target)
        ignored_requirement_auth.symlink_to(ignored_requirement_target)
        require(
            ignored_requirement_auth.is_symlink(),
            "ignored-requirement account was not symlinked",
        )
        ignored_requirement_before = ignored_requirement_target.read_bytes()
        ignored_requirement_status = run(
            [codex, "login", "status"], repo, ignored_requirement_env,
        )
        require(
            ignored_requirement_status.returncode == 0,
            "native Codex applied the config-only requirement key",
        )

        def ignored_requirement_review(
            helper_path: Path,
            status_path: Path,
            scenario: str,
        ) -> str:
            trace_before = len(invocation_trace.read_text(encoding="utf-8").splitlines())
            auth_trace_before = len(
                exec_auth_trace.read_text(encoding="utf-8").splitlines()
            ) if exec_auth_trace.exists() else 0
            requests_before = len(ProofHandler.authorization_headers)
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
                    "--engine-timeout-seconds",
                    "20",
                    "--status-output",
                    str(status_path),
                    "--no-web-search",
                ],
                repo,
                ignored_requirement_env,
            )
            require(result.returncode != 0, f"disposable {scenario} unexpectedly succeeded")
            require(status_path.is_file(), f"{scenario} status was absent")
            status = json.loads(status_path.read_text(encoding="utf-8"))
            require(status.get("reviewer_exit_code") is not None, f"{scenario} missed exec")
            invocations = [
                json.loads(line)
                for line in invocation_trace.read_text(encoding="utf-8").splitlines()[trace_before:]
            ]
            require(any("exec" in invocation for invocation in invocations), f"{scenario} missed exec")
            headers = ProofHandler.authorization_headers[requests_before:]
            require(
                all(header == f"Bearer {SYNTHETIC_FILE_KEY}" for header in headers),
                f"{scenario} changed to the configured fallback",
            )
            auth_shas = [
                json.loads(line)
                for line in exec_auth_trace.read_text(encoding="utf-8").splitlines()[auth_trace_before:]
            ]
            require(len(auth_shas) == 1 and isinstance(auth_shas[0], str), f"{scenario} account was absent")
            diagnostic = result.stdout + result.stderr
            require(
                SYNTHETIC_FILE_KEY not in diagnostic
                and SYNTHETIC_FALLBACK_KEY not in diagnostic,
                f"synthetic key appeared in {scenario} diagnostics",
            )
            return auth_shas[0]

        rewrite_openai_api.write_text("enabled", encoding="utf-8")
        try:
            release_ignored_requirement_sha = ignored_requirement_review(
                release_helper,
                scratch / "release-ignored-requirement-status.json",
                "v0.12.0 ignored-requirement review",
            )
            candidate_ignored_requirement_sha = ignored_requirement_review(
                helper,
                scratch / "candidate-ignored-requirement-status.json",
                "candidate ignored-requirement review",
            )
        finally:
            rewrite_openai_api.unlink(missing_ok=True)
        expected_ignored_requirement_sha = hashlib.sha256(
            ignored_requirement_before
        ).hexdigest()
        require(
            release_ignored_requirement_sha == expected_ignored_requirement_sha
            and candidate_ignored_requirement_sha == expected_ignored_requirement_sha,
            "ignored-requirement account changed across the upgrade",
        )
        require(
            ignored_requirement_auth.is_symlink()
            and ignored_requirement_target.read_bytes() == ignored_requirement_before,
            "ignored-requirement symlink or auth bytes changed",
        )
        requirements_path.unlink()

        requirements_path.write_text(
            'allowed_login_methods = ["api"]\n', encoding="utf-8",
        )
        managed_api_home = scratch / "managed-api-codex-home"
        managed_api_home.mkdir()
        (managed_api_home / "config.toml").write_text(
            'cli_auth_credentials_store = "file"\n'
            'forced_login_method = "chatgpt"\n'
            f'openai_base_url = "http://127.0.0.1:{port}/v1"\n',
            encoding="utf-8",
        )
        managed_api_env = signed_out_env.copy()
        managed_api_env["CODEX_HOME"] = str(managed_api_home)
        managed_api_env["CODEX_API_KEY"] = SYNTHETIC_API_KEY
        managed_api_status_path = scratch / "managed-api-status.json"
        managed_api_result = run(
            [*helper_command, "--status-output", str(managed_api_status_path)],
            repo,
            managed_api_env,
        )
        require(
            managed_api_result.returncode != 0,
            "disposable managed API review unexpectedly succeeded",
        )
        require(managed_api_status_path.is_file(), "managed API review status was absent")
        managed_api_status = json.loads(managed_api_status_path.read_text(encoding="utf-8"))
        require(
            managed_api_status.get("reviewer_exit_code") is not None,
            "managed API reviewer did not launch",
        )
        require(
            SYNTHETIC_API_KEY not in managed_api_result.stdout + managed_api_result.stderr,
            "synthetic managed API key appeared in diagnostics",
        )
        requirements_path.unlink()

        link_home = scratch / "link-codex-home"
        link_home.mkdir()
        (link_home / "auth.json").write_text(
            '{"auth_mode":"chatgpt"}', encoding="utf-8",
        )
        (link_home / "config.toml").write_text(
            "\n".join((
                'model_provider = "review_api"',
                'cli_auth_credentials_store = "file"',
                'forced_login_method = "chatgpt"',
                "",
                "[model_providers.review_api]",
                'name = "AI-1197 configured fallback"',
                'base_url = "https://api.openai.com/v1"',
                'wire_api = "responses"',
                "requires_openai_auth = false",
                "",
                "[model_providers.review_api.auth]",
                f"command = {json.dumps(sys.executable)}",
                "",
            )),
            encoding="utf-8",
        )
        link_env = signed_out_env.copy()
        link_env["CODEX_HOME"] = str(link_home)

        def run_with_runtime_link_denied(
            command: list[str], command_env: dict[str, str],
            *, create_home: bool = False,
        ) -> subprocess.CompletedProcess[str]:
            principal_result = run(["whoami"], ROOT, os.environ.copy())
            require(principal_result.returncode == 0, "Windows principal was unavailable")
            principal = principal_result.stdout.strip()
            require(bool(principal), "Windows principal was empty")
            temp_root = Path(tempfile.gettempdir())
            existing = set(temp_root.glob("autoreview-codex-runtime.*"))
            ready = threading.Event()
            stop = threading.Event()
            denied_homes: list[Path] = []

            def deny_link_creation() -> None:
                while not stop.is_set():
                    for runtime_path in temp_root.glob("autoreview-codex-runtime.*"):
                        runtime_home = runtime_path / "codex-home"
                        if runtime_path in existing or runtime_home in denied_homes:
                            continue
                        if create_home:
                            try:
                                runtime_home.mkdir(exist_ok=True)
                            except OSError:
                                continue
                        if not runtime_home.is_dir():
                            continue
                        denied = run(
                            ["icacls", str(runtime_home), "/deny", f"{principal}:(WD)"],
                            ROOT,
                            os.environ.copy(),
                        )
                        if denied.returncode == 0:
                            denied_homes.append(runtime_home)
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
                            ["icacls", str(runtime_home), "/remove:d", principal],
                            ROOT,
                            os.environ.copy(),
                        )
            require(ready.is_set(), "Windows runtime link denial was not applied")
            return result

        old_argv = sys.argv
        old_environment = os.environ.copy()
        original_prepare = helper_module["prepare_codex_runtime_auth"]
        original_login_missing = helper_module["codex_subscription_login_missing"]
        reviewer_started = False
        link_attempted = False

        def deny_runtime_link(repo_path: Path, runtime_home: Path) -> bool:
            nonlocal link_attempted
            link_attempted = True
            runtime_home.mkdir(parents=True, exist_ok=True)
            (runtime_home / "auth.json").write_text("occupied", encoding="utf-8")
            return original_prepare(repo_path, runtime_home)

        def record_fallback_start(
            _args: object,
            _repo: Path,
            _review_root: Path,
            _runtime_root: Path,
            _schema_path: Path,
            output_path: Path,
            _model: str,
            **kwargs: object,
        ) -> list[str]:
            nonlocal reviewer_started
            reviewer_started = True
            auth_config = kwargs.get("auth_config")
            require(
                isinstance(auth_config, list)
                and 'model_provider="review_api"' in auth_config,
                "missing-login proof did not select the configured fallback",
            )
            script = (
                "from pathlib import Path; "
                f"Path({str(output_path)!r}).write_text('clean', encoding='utf-8')"
            )
            return [sys.executable, "-c", script]

        requirements_path.write_text(
            'allowed_login_methods = ["chatgpt"]\n', encoding="utf-8",
        )
        try:
            os.environ.clear()
            os.environ.update(link_env)
            fallback = helper_module["load_codex_auth_fallback_route"](
                repo, [], command_auth=False,
            )
            require(fallback is not None, "configured link-failure fallback was unavailable")
            helper_module["run_codex"].__globals__["prepare_codex_runtime_auth"] = deny_runtime_link
            helper_module["run_codex"].__globals__["codex_subscription_login_missing"] = (
                lambda *_args, **_kwargs: True
            )
            helper_module["run_codex"].__globals__["codex_command"] = record_fallback_start
            sys.argv = [
                str(helper), "--mode", "branch", "--base", "HEAD~1",
                "--codex-bin", codex, "--model", "proof-model",
                "--engine-timeout-seconds", "20", "--no-web-search",
            ]
            reviewer = helper_module["reviewer_args"](helper_module["parse_args"]())[0]
            fallback_output = helper_module["run_codex"](
                reviewer, repo, "missing login fallback proof",
            )
            require(fallback_output == "clean", "configured fallback did not start")
        finally:
            helper_module["run_codex"].__globals__["prepare_codex_runtime_auth"] = original_prepare
            helper_module["run_codex"].__globals__["codex_subscription_login_missing"] = original_login_missing
            sys.argv = old_argv
            os.environ.clear()
            os.environ.update(old_environment)
        require(reviewer_started, "configured fallback reviewer did not start")
        require(not link_attempted, "missing-login fallback required a credential link")
        requirements_path.unlink()

        reviewer_started = False
        link_attempted = False
        try:
            os.environ.clear()
            os.environ.update(link_env)
            helper_module["run_codex"].__globals__["prepare_codex_runtime_auth"] = deny_runtime_link
            helper_module["run_codex"].__globals__["codex_subscription_login_missing"] = (
                lambda *_args, **_kwargs: False
            )
            helper_module["run_codex"].__globals__["codex_command"] = record_fallback_start
            sys.argv = [
                str(helper), "--mode", "branch", "--base", "HEAD~1",
                "--codex-bin", codex, "--model", "proof-model",
                "--engine-timeout-seconds", "20", "--no-web-search",
            ]
            reviewer = helper_module["reviewer_args"](helper_module["parse_args"]())[0]
            try:
                helper_module["run_codex"](reviewer, repo, "link failure proof")
            except SystemExit as exc:
                require(
                    "unable to isolate Codex file authentication" in str(exc),
                    "credential-link failure changed",
                )
            else:
                raise RuntimeError("credential-link failure did not stop review")
        finally:
            helper_module["run_codex"].__globals__["prepare_codex_runtime_auth"] = original_prepare
            helper_module["run_codex"].__globals__["codex_subscription_login_missing"] = original_login_missing
            sys.argv = old_argv
            os.environ.clear()
            os.environ.update(old_environment)
        require(link_attempted, "selected file route did not attempt the credential link")
        require(not reviewer_started, "credential-link failure changed the selected route")

        force_login_success.write_text("selected", encoding="utf-8")
        actual_selected_status_path = scratch / "actual-link-selected-status.json"
        actual_selected_command = list(helper_command)
        actual_selected_command[actual_selected_command.index(codex)] = str(wrapper)
        actual_selected_command.extend([
            "--status-output", str(actual_selected_status_path),
        ])
        actual_selected = run_with_runtime_link_denied(
            actual_selected_command,
            link_env,
        )
        force_login_success.unlink()
        actual_selected_text = actual_selected.stdout + actual_selected.stderr
        require(
            actual_selected.returncode != 0
            and "unable to isolate Codex file authentication" in actual_selected_text,
            "actual Windows link denial did not preserve the selected file route",
        )

        force_login_missing.write_text("fallback", encoding="utf-8")
        actual_fallback_status_path = scratch / "actual-link-fallback-status.json"
        actual_fallback_command = [
            value for value in helper_command if value != "--codex-no-fallback"
        ]
        actual_fallback_command[actual_fallback_command.index(codex)] = str(wrapper)
        actual_fallback_command.extend([
            "--status-output", str(actual_fallback_status_path),
        ])
        actual_fallback = run_with_runtime_link_denied(
            actual_fallback_command,
            link_env,
        )
        force_login_missing.unlink()
        require(actual_fallback.returncode != 0, "disposable fallback review unexpectedly succeeded")
        require(actual_fallback_status_path.is_file(), "actual fallback status was absent")
        actual_fallback_status = json.loads(
            actual_fallback_status_path.read_text(encoding="utf-8")
        )
        require(
            actual_fallback_status.get("reviewer_exit_code") is not None,
            "actual Windows link denial blocked the configured fallback",
        )
        require(
            "unable to isolate Codex file authentication"
            not in actual_fallback.stdout + actual_fallback.stderr,
            "actual fallback attempted the denied credential link",
        )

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
        login = run([codex, "login", "status"], repo, env)
        login_lines = [line.strip() for line in (login.stdout + "\n" + login.stderr).splitlines() if line.strip()]
        require(login.returncode == 1 and login_lines == ["Not logged in"], "account storage was not empty")
        requests_before_provider = len(ProofHandler.requests)
        methods_before_provider = len(ProofHandler.request_methods)
        helper_result = run(helper_command, repo, env)
        provider_requests = ProofHandler.requests[requests_before_provider:]
        provider_methods = ProofHandler.request_methods[methods_before_provider:]
        require(provider_requests, "shipped helper never reached the disposable provider")
        require(
            any(
                method == "POST" and valid
                for method, (_path, valid) in zip(provider_methods, provider_requests, strict=True)
            ),
            "provider request did not use the synthetic key",
        )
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
                require(
                    SYNTHETIC_KEY not in diagnostic and SYNTHETIC_FILE_KEY not in diagnostic,
                    f"synthetic key appeared in {scenario} diagnostic",
                )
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
        direct_keyring_seeded = run(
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
            file_env,
            input_text=SYNTHETIC_KEY,
        )
        require(direct_keyring_seeded.returncode == 0, "direct keyring account could not be seeded")
        file_seeded = run(
            [codex, "-c", 'cli_auth_credentials_store="file"', "login", "--with-api-key"],
            repo,
            file_env,
            input_text=SYNTHETIC_FILE_KEY,
        )
        require(file_seeded.returncode == 0, "file account could not be seeded")
        require((file_home / "auth.json").is_file(), "file account was not written")
        file_auth_before = (file_home / "auth.json").read_bytes()
        system_config_path.write_text(
            "\n".join(
                [
                    'model_provider = "openai"',
                    'cli_auth_credentials_store = "keyring"',
                    f'openai_base_url = "http://127.0.0.1:{port}/v1"',
                    "",
                    "[features]",
                    "secret_auth_storage = false",
                    "",
                ]
            ),
            encoding="utf-8",
        )
        requirements_path.write_text(
            'cli_auth_credentials_store = "auto"\n',
            encoding="utf-8",
        )
        keyring_status = run(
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
            file_env,
        )
        require(
            keyring_status.returncode == 0,
            "direct keyring account was unavailable",
        )
        file_status = run(
            [codex, "-c", 'cli_auth_credentials_store="file"', "login", "status"],
            repo,
            file_env,
        )
        require(file_status.returncode == 0, "file account was unavailable")
        requests_before_release_file = len(ProofHandler.requests)
        release_file_status, release_file_result = account_review(
            release_helper,
            scratch / "release-file-status.json",
            file_env,
            "managed-auto-file-auth",
        )
        release_file_headers = ProofHandler.authorization_headers[requests_before_release_file:]
        requests_before_candidate_file = len(ProofHandler.requests)
        candidate_file_status, candidate_file_result = account_review(
            helper,
            scratch / "candidate-file-status.json",
            file_env,
            "managed-auto-file-auth",
        )
        candidate_file_headers = ProofHandler.authorization_headers[requests_before_candidate_file:]
        for label, result in (
            ("release", release_file_result),
            ("candidate", candidate_file_result),
        ):
            diagnostic = result.stderr[-4000:]
            require(
                SYNTHETIC_KEY not in diagnostic and SYNTHETIC_FILE_KEY not in diagnostic,
                "synthetic key appeared in file-auth diagnostic",
            )
            print(f"{label}_file_stderr=" + diagnostic.replace(str(scratch), "<scratch>"))
        require(release_file_headers, "v0.12.0 managed-auto review did not reach the endpoint")
        require(candidate_file_headers, "candidate managed-auto review did not reach the endpoint")
        expected_file_header = f"Bearer {SYNTHETIC_FILE_KEY}"
        require(
            all(header == expected_file_header for header in release_file_headers),
            "v0.12.0 managed-auto account changed",
        )
        require(
            all(header == expected_file_header for header in candidate_file_headers),
            "candidate managed-auto account changed from v0.12.0",
        )
        require((file_home / "auth.json").read_bytes() == file_auth_before, "file account record changed")
        require(
            run(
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
                file_env,
            ).returncode == 0,
            "direct keyring account record changed",
        )
        requirements_path.unlink()

        system_config_path.write_text(
            'cli_auth_credentials_store = "auto"\n', encoding="utf-8",
        )
        requirements_path.write_text(
            'allowed_login_methods = ["api", "chatgpt"]\n',
            encoding="utf-8",
        )
        excluded_api_home = scratch / "excluded-api-codex-home"
        excluded_api_home.mkdir()
        excluded_api_config = "\n".join((
                'model_provider = "review_api"',
                'cli_auth_credentials_store = "file"',
                'forced_login_method = "chatgpt"',
                "",
                "[model_providers.review_api]",
                'name = "AI-1197 policy-ineligible API fallback"',
                'base_url = "https://api.openai.com/v1"',
                'wire_api = "responses"',
                "requires_openai_auth = false",
                "",
                "[model_providers.review_api.auth]",
                f"command = {json.dumps(str(fallback_token_command))}",
                "",
            ))
        (excluded_api_home / "config.toml").write_text(
            excluded_api_config,
            encoding="utf-8",
        )
        excluded_api_env = signed_out_env.copy()
        excluded_api_env["CODEX_HOME"] = str(excluded_api_home)
        print("policy_excluded_setup=true", flush=True)
        excluded_api_seed = run(
            [
                codex,
                "-c",
                'cli_auth_credentials_store="file"',
                "-c",
                'forced_login_method="api"',
                "login",
                "--with-api-key",
            ],
            repo,
            excluded_api_env,
            input_text=SYNTHETIC_FILE_KEY,
        )
        require(excluded_api_seed.returncode == 0, "excluded file API login could not be seeded")
        print("policy_excluded_seed=true", flush=True)
        excluded_auth_path = excluded_api_home / "auth.json"
        require(excluded_auth_path.is_file(), "excluded file API login was absent")
        excluded_auth_before = excluded_auth_path.read_bytes()
        release_module = runpy.run_path(str(release_helper))
        print("policy_excluded_release_loaded=true", flush=True)
        saved_environment = os.environ.copy()
        try:
            os.environ.clear()
            os.environ.update(excluded_api_env)
            for module, label in (
                (release_module, "v0.12.0"),
                (helper_module, "candidate"),
            ):
                try:
                    fallback = module["load_codex_auth_fallback_route"](
                        repo, [], command_auth=False,
                    )
                except SystemExit as exc:
                    raise RuntimeError(
                        f"{label} fallback validation failed: {exc}"
                    ) from None
                require(fallback is not None, f"{label} fallback was unavailable")
                print(
                    f"policy_excluded_{label}_route={str(fallback is not None).lower()}",
                    flush=True,
                )
        finally:
            os.environ.clear()
            os.environ.update(saved_environment)
        status_requests_before = len(ProofHandler.requests)
        excluded_native_status = run(
            [codex, "login", "status"], repo, excluded_api_env,
        )
        excluded_native_lines = [
            line.strip()
            for line in (
                excluded_native_status.stdout + "\n" + excluded_native_status.stderr
            ).splitlines()
            if line.strip()
        ]
        require(
            excluded_native_status.returncode == 1
            and excluded_native_lines == ["Not logged in"],
            "native policy did not exclude the file API login",
        )
        require(
            len(ProofHandler.requests) == status_requests_before,
            "native policy status made an HTTP request",
        )
        print("policy_excluded_native_status=true", flush=True)
        excluded_wrapper_status = run(
            [str(wrapper), "login", "status"], repo, excluded_api_env,
        )
        excluded_wrapper_lines = [
            line.strip()
            for line in (
                excluded_wrapper_status.stdout + "\n" + excluded_wrapper_status.stderr
            ).splitlines()
            if line.strip()
        ]
        require(
            excluded_wrapper_status.returncode == 1
            and excluded_wrapper_lines == ["Not logged in"],
            "wrapped native policy did not exclude the file API login",
        )
        print("policy_excluded_wrapper_status=true", flush=True)

        def policy_excluded_fallback_review(
            helper_path: Path,
            status_path: Path,
            scenario: str,
            *,
            expect_fallback: bool,
            expected_login_status_count: int = 1,
        ) -> subprocess.CompletedProcess[str]:
            if keyring_exec_marker.exists():
                keyring_exec_marker.unlink()
            trace_before = len(invocation_trace.read_text(encoding="utf-8").splitlines())
            requests_before = len(ProofHandler.requests)
            ProofHandler.exec_marker = keyring_exec_marker
            ProofHandler.requests_before_exec.clear()
            command = [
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
            ]
            try:
                result = run_with_runtime_link_denied(
                    command, excluded_api_env, create_home=True,
                )
            finally:
                ProofHandler.exec_marker = None
            require(result.returncode != 0, f"disposable {scenario} unexpectedly succeeded")
            invocations = [
                json.loads(line)
                for line in invocation_trace.read_text(encoding="utf-8").splitlines()[trace_before:]
            ]
            require(
                sum(invocation[-2:] == ["login", "status"] for invocation in invocations)
                == expected_login_status_count,
                f"{scenario} changed the bounded login probe",
            )
            diagnostic = result.stdout + result.stderr
            if not expect_fallback:
                require(
                    "unable to isolate Codex file authentication" in diagnostic,
                    f"{scenario} did not reproduce the released link failure",
                )
                require(
                    not any("exec" in invocation for invocation in invocations),
                    f"{scenario} unexpectedly reached codex exec",
                )
                require(
                    len(ProofHandler.requests) == requests_before,
                    f"{scenario} made an HTTP request before the link failure",
                )
                return result
            require(status_path.is_file(), f"{scenario} status was absent")
            status = json.loads(status_path.read_text(encoding="utf-8"))
            require(isinstance(status, dict), f"{scenario} status was invalid")
            require(status.get("reviewer_exit_code") is not None, f"{scenario} fallback did not start")
            require(
                "unable to isolate Codex file authentication"
                not in result.stdout + result.stderr,
                f"{scenario} attempted the denied credential link",
            )
            require(
                any("exec" in invocation for invocation in invocations),
                f"{scenario} missed codex exec",
            )
            require(
                not any(ProofHandler.requests_before_exec),
                f"{scenario} made an HTTP request before codex exec",
            )
            headers = ProofHandler.authorization_headers[requests_before:]
            redacted_diagnostic = diagnostic.replace(
                SYNTHETIC_FILE_KEY, "<file-key>",
            ).replace(SYNTHETIC_FALLBACK_KEY, "<fallback-key>")
            require(
                headers,
                f"{scenario} did not reach the disposable endpoint; "
                f"status={status!r}; invocations={invocations!r}; "
                f"diagnostic={redacted_diagnostic[-4000:]!r}",
            )
            require(
                all(header == f"Bearer {SYNTHETIC_FALLBACK_KEY}" for header in headers),
                f"{scenario} changed the fallback credential",
            )
            require(
                SYNTHETIC_FILE_KEY not in diagnostic
                and SYNTHETIC_FALLBACK_KEY not in diagnostic,
                f"synthetic key appeared in {scenario} diagnostics",
            )
            return result

        rewrite_review_api.write_text("enabled", encoding="utf-8")
        try:
            policy_excluded_fallback_review(
                release_helper,
                scratch / "release-excluded-api-fallback-status.json",
                "v0.12.0 excluded API fallback",
                expect_fallback=True,
            )
            print("policy_excluded_release_fallback=true", flush=True)
            policy_excluded_fallback_review(
                helper,
                scratch / "candidate-excluded-api-fallback-status.json",
                "candidate excluded API fallback",
                expect_fallback=True,
            )
        finally:
            rewrite_review_api.unlink(missing_ok=True)
        print("policy_excluded_candidate_fallback=true", flush=True)
        print("policy_excluded_allowed_both=true", flush=True)
        require(
            excluded_auth_path.read_bytes() == excluded_auth_before,
            "excluded file API login changed",
        )
        requirements_path.write_text(
            'cli_auth_credentials_store = "auto"\n'
            'allowed_login_methods = ["chatgpt"]\n',
            encoding="utf-8",
        )
        (excluded_api_home / "config.toml").write_text(
            excluded_api_config.replace(
                'cli_auth_credentials_store = "file"',
                'cli_auth_credentials_store = "auto"',
            ),
            encoding="utf-8",
        )
        managed_auto_status_requests = len(ProofHandler.requests)
        managed_auto_native_status = run(
            [codex, "login", "status"], repo, excluded_api_env,
        )
        require(
            managed_auto_native_status.returncode == 1,
            "managed-auto native status unexpectedly found an eligible login",
        )
        require(
            len(ProofHandler.requests) == managed_auto_status_requests,
            "managed-auto native status made an HTTP request",
        )
        managed_auto_no_fallback_status_path = (
            scratch / "candidate-managed-auto-no-fallback-status.json"
        )
        managed_auto_no_fallback_trace_before = len(
            invocation_trace.read_text(encoding="utf-8").splitlines()
        )
        managed_auto_no_fallback_requests_before = len(ProofHandler.requests)
        guard_delete_probe.write_text("enabled", encoding="utf-8")
        try:
            managed_auto_no_fallback = run(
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
                    str(managed_auto_no_fallback_status_path),
                    "--no-web-search",
                ],
                repo,
                excluded_api_env,
            )
        finally:
            guard_delete_probe.unlink(missing_ok=True)
        require(
            managed_auto_no_fallback.returncode != 0,
            "managed-auto no-fallback review unexpectedly succeeded",
        )
        require(
            managed_auto_no_fallback_status_path.is_file(),
            "managed-auto no-fallback status was absent",
        )
        managed_auto_no_fallback_status = json.loads(
            managed_auto_no_fallback_status_path.read_text(encoding="utf-8")
        )
        require(
            managed_auto_no_fallback_status.get("reviewer_exit_code") is not None,
            "managed-auto no-fallback reviewer did not launch",
        )
        managed_auto_no_fallback_invocations = [
            json.loads(line)
            for line in invocation_trace.read_text(encoding="utf-8").splitlines()[
                managed_auto_no_fallback_trace_before:
            ]
        ]
        require(
            any("exec" in invocation for invocation in managed_auto_no_fallback_invocations),
            "managed-auto no-fallback review missed codex exec",
        )
        require(
            guard_delete_result.is_file()
            and guard_delete_result.read_text(encoding="utf-8") in {"5", "32"},
            "managed-auto no-fallback auth deletion was not denied",
        )
        require(
            excluded_auth_path.is_file()
            and excluded_auth_path.read_bytes() == excluded_auth_before,
            "managed-auto no-fallback changed file authentication",
        )
        require(
            len(ProofHandler.requests) == managed_auto_no_fallback_requests_before,
            "managed-auto no-fallback made an HTTP request",
        )
        rewrite_review_api.write_text("enabled", encoding="utf-8")
        try:
            policy_excluded_fallback_review(
                release_helper,
                scratch / "release-managed-auto-fallback-status.json",
                "v0.12.0 managed-auto excluded API fallback",
                expect_fallback=True,
            )
            policy_excluded_fallback_review(
                helper,
                scratch / "candidate-managed-auto-fallback-status.json",
                "candidate managed-auto excluded API fallback",
                expect_fallback=True,
                expected_login_status_count=0,
            )
        finally:
            rewrite_review_api.unlink(missing_ok=True)
        require(
            excluded_auth_path.read_bytes() == excluded_auth_before,
            "managed-auto excluded file API login changed",
        )
        print("managed_auto_release_fallback=true", flush=True)
        print("managed_auto_candidate_fallback=true", flush=True)
        print("managed_auto_candidate_login_probe_count=0", flush=True)
        print("managed_auto_fallback_auth_bytes_unchanged=true", flush=True)
        print("managed_auto_windows_link_denied=true", flush=True)
        print("managed_auto_no_fallback_auth_delete_denied=true", flush=True)
        print("managed_auto_no_fallback_auth_bytes_unchanged=true", flush=True)
        requirements_path.unlink()
        system_config_path.write_text(
            'cli_auth_credentials_store = "file"\n'
            'forced_login_method = "chatgpt"\n',
            encoding="utf-8",
        )
        (excluded_api_home / "config.toml").write_text(
            "\n".join(
                line
                for line in excluded_api_config.splitlines()
                if not line.startswith("cli_auth_credentials_store")
                and not line.startswith("forced_login_method")
            )
            + "\n",
            encoding="utf-8",
        )
        system_default_auth_target = scratch / "system-default-auth-target.json"
        excluded_auth_path.replace(system_default_auth_target)
        excluded_auth_path.symlink_to(system_default_auth_target)
        rewrite_review_api.write_text("enabled", encoding="utf-8")
        try:
            policy_excluded_fallback_review(
                helper,
                scratch / "candidate-system-file-default-status.json",
                "candidate system file default fallback",
                expect_fallback=True,
                expected_login_status_count=0,
            )
        finally:
            rewrite_review_api.unlink(missing_ok=True)
        require(
            excluded_auth_path.is_symlink()
            and excluded_auth_path.resolve(strict=True)
            == system_default_auth_target.resolve(strict=True),
            "system file default changed the authentication symlink",
        )
        require(
            system_default_auth_target.read_bytes() == excluded_auth_before,
            "system file default changed authentication bytes",
        )
        print("system_file_default_fallback_before_native=true", flush=True)
        print("system_file_default_auth_symlink_preserved=true", flush=True)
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
        print("signed_out_status=reviewer_unavailable")
        print("signed_out_reviewer_exit_null=true")
        print("signed_out_codex_exec_launches=0")
        print("pat_preflight_http_requests=0")
        print("pat_login_status_invocations=0")
        print("pat_account_and_cache_unchanged=true")
        print("system_keyring_auth_file_absent=true")
        print("system_keyring_preflight_http_requests=0")
        print("system_keyring_login_status_invocations=0")
        print(f"system_keyring_exec_reviewer_exit={system_keyring_exec_status['reviewer_exit_code']}")
        print("system_keyring_codex_exec_reached=true")
        print("system_keyring_requests_before_exec=0")
        print("trusted_project_keyring_auth_file_absent=true")
        print("trusted_project_keyring_login_probe_count=1")
        print("trusted_project_keyring_codex_exec_reached=true")
        print("trusted_project_keyring_requests_before_exec=0")
        print("trusted_project_chatgpt_release_exec_reached=true")
        print("trusted_project_chatgpt_candidate_exec_reached=true")
        print("trusted_project_chatgpt_account_preserved=true")
        print("trusted_project_chatgpt_auth_bytes_unchanged=true")
        print(f"api_override_reviewer_exit={api_status['reviewer_exit_code']}")
        print("api_override_endpoint_received=true")
        print("system_chatgpt_default_status=reviewer_unavailable")
        print("system_chatgpt_default_reviewer_exit_null=true")
        print("system_chatgpt_default_codex_exec_launches=0")
        print("system_chatgpt_default_preflight_http_requests=0")
        print("requirements_forced_login_ignored_by_native=true")
        print("requirements_forced_login_release_file_account=true")
        print("requirements_forced_login_candidate_file_account=true")
        print("requirements_forced_login_symlink_preserved=true")
        print("requirements_forced_login_auth_bytes_unchanged=true")
        print(f"managed_api_reviewer_exit={managed_api_status['reviewer_exit_code']}")
        print("managed_api_disagreement_reached_codex_exec=true")
        print("missing_login_fallback_before_link=true")
        print("credential_link_failure_preserved_route=true")
        print("actual_windows_link_permission_denied=true")
        print("actual_link_denial_fallback_started=true")
        print("actual_link_denial_selected_route_stopped=true")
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
        print("managed_auto_release_file_account=true")
        print("managed_auto_candidate_file_account=true")
        print("current_requirements_override_legacy_store=true")
        print("managed_auto_file_record_preserved=true")
        print("managed_auto_keyring_record_preserved=true")
        print("policy_excluded_file_api_login=true")
        print("policy_excluded_fallback_preflight_http_requests=0")
        print("policy_excluded_fallback_release_endpoint_received=true")
        print("policy_excluded_fallback_candidate_endpoint_received=true")
        print("policy_excluded_fallback_auth_bytes_unchanged=true")
        print("policy_excluded_fallback_windows_link_denied=true")
        print("policy_excluded_system_auto_operator_file=true")
        print(f"system_provider_reviewer_exit={provider_status['reviewer_exit_code']}")
        print("system_provider_empty_account=true")
        print("system_provider_codex_api_key_unset=true")
        print("system_provider_endpoint_received=true")

    server.shutdown()
    server.server_close()


if __name__ == "__main__":
    try:
        main()
    except BaseException:
        traceback.print_exc()
        raise
