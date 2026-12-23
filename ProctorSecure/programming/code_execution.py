"""Restricted code execution sandbox for Python and Java student submissions."""

import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

MAX_CODE_BYTES = 64 * 1024
EXECUTION_TIMEOUT_SECONDS = 5
MAX_OUTPUT_CHARS = 4000

_PYTHON_BLOCKED_PATTERNS = [
    (r"\bimport\s+(subprocess|socket|ctypes|multiprocessing|pty|fcntl|resource)\b", "Blocked restricted module import"),
    (r"\bfrom\s+(subprocess|socket|ctypes|multiprocessing|pty|fcntl|resource)\s+import\b", "Blocked restricted module import"),
    (r"\bos\.(system|popen|exec\w*|spawn\w*|fork|kill|remove|unlink|rmdir)\b", "Blocked OS process/filesystem operation"),
    (r"\bshutil\.(rmtree|move|copy)\b", "Blocked filesystem mutation operation"),
    (r"\b(__import__|eval|exec)\s*\(", "Blocked dynamic code execution call"),
]

_JAVA_BLOCKED_PATTERNS = [
    (r"\bRuntime\.getRuntime\s*\(", "Blocked Runtime.getRuntime() execution"),
    (r"\bProcessBuilder\b", "Blocked ProcessBuilder execution"),
    (r"\bjava\.net\.(Socket|ServerSocket|URL|HttpURLConnection)\b", "Blocked network API usage"),
    (r"\bjava\.nio\.file\.Files\.(delete|write|move|copy)\b", "Blocked restricted filesystem write"),
]


def _check_static_safety(language: str, source_code: str) -> Optional[str]:
    if not source_code or not source_code.strip():
        return "Source code cannot be empty."
    if len(source_code.encode("utf-8")) > MAX_CODE_BYTES:
        return "Source code exceeds the 64 KB size limit."

    patterns = _PYTHON_BLOCKED_PATTERNS if language == "python" else _JAVA_BLOCKED_PATTERNS
    for pattern, reason in patterns:
        if re.search(pattern, source_code):
            return f"Security policy violation: {reason}."
    return None


def _docker_sandbox_available() -> Tuple[bool, str]:
    """Check if Docker daemon is active and a suitable sandbox image exists locally."""
    docker_bin = shutil.which("docker")
    if not docker_bin:
        return False, ""
    try:
        info = subprocess.run(
            [docker_bin, "info", "--format", "{{.ServerVersion}}"],
            capture_output=True,
            text=True,
            timeout=2,
            shell=False,
        )
        if info.returncode != 0:
            return False, ""
        for candidate in ("proctorsecure:latest", "python:3.12-slim"):
            img = subprocess.run(
                [docker_bin, "images", "-q", candidate],
                capture_output=True,
                text=True,
                timeout=2,
                shell=False,
            )
            if img.returncode == 0 and img.stdout.strip():
                return True, candidate
    except (subprocess.TimeoutExpired, OSError):
        pass
    return False, ""


def _safe_subprocess_env() -> Dict[str, str]:
    """Return a minimal environment without application secrets or API tokens."""
    clean = {}
    for key in ("PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "LANG", "LC_ALL"):
        val = os.environ.get(key)
        if val:
            clean[key] = val
    clean["PYTHONDONTWRITEBYTECODE"] = "1"
    clean["PYTHONUNBUFFERED"] = "1"
    return clean


def _detect_java_class_name(source_code: str) -> str:
    match = re.search(r"\bpublic\s+class\s+([A-Za-z_][A-Za-z0-9_]*)\b", source_code)
    if match:
        return match.group(1)
    match_cls = re.search(r"\bclass\s+([A-Za-z_][A-Za-z0-9_]*)\b", source_code)
    return match_cls.group(1) if match_cls else "Main"


def _run_python_case(
    work_dir: Path,
    source_code: str,
    stdin_data: str,
    docker_image: str = "",
) -> Tuple[str, str, int]:
    script_path = work_dir / "solution.py"
    script_path.write_text(source_code, encoding="utf-8")

    start = time.perf_counter()
    if docker_image:
        docker_bin = shutil.which("docker") or "docker"
        cmd = [
            docker_bin, "run", "--rm", "-i",
            "--network=none",
            "--memory=128m",
            "--cpus=0.5",
            "--pids-limit=64",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            "--read-only",
            "--tmpfs", "/tmp:rw,noexec,nosuid,size=16m",
            "-v", f"{str(work_dir)}:/work:ro",
            "-w", "/work",
            docker_image,
            "python", "-I", "/work/solution.py",
        ]
    else:
        cmd = [sys.executable, "-I", str(script_path)]

    try:
        proc = subprocess.run(
            cmd,
            input=stdin_data,
            capture_output=True,
            text=True,
            timeout=EXECUTION_TIMEOUT_SECONDS,
            cwd=str(work_dir),
            env=_safe_subprocess_env(),
            shell=False,
        )
        elapsed_ms = int((time.perf_counter() - start) * 1000)
        stdout = (proc.stdout or "")[:MAX_OUTPUT_CHARS]
        stderr = (proc.stderr or "")[:MAX_OUTPUT_CHARS]
        if proc.returncode != 0 and not stderr:
            stderr = f"Exited with non-zero status ({proc.returncode})."
        return stdout, stderr, elapsed_ms
    except subprocess.TimeoutExpired:
        elapsed_ms = int((time.perf_counter() - start) * 1000)
        return "", f"Time Limit Exceeded ({EXECUTION_TIMEOUT_SECONDS}s)", elapsed_ms
    except OSError as exc:
        elapsed_ms = int((time.perf_counter() - start) * 1000)
        return "", f"Execution error: {exc}", elapsed_ms


def _compile_and_run_java(
    work_dir: Path,
    source_code: str,
    test_cases: List[Dict[str, Any]],
) -> Tuple[Optional[str], List[Tuple[str, str, int]]]:
    javac_bin = shutil.which("javac")
    java_bin = shutil.which("java")
    if not javac_bin or not java_bin:
        return "Java compiler/runtime (javac/java) is not installed on this host.", []

    class_name = _detect_java_class_name(source_code)
    java_file = work_dir / f"{class_name}.java"
    java_file.write_text(source_code, encoding="utf-8")

    try:
        comp = subprocess.run(
            [javac_bin, str(java_file)],
            capture_output=True,
            text=True,
            timeout=10,
            cwd=str(work_dir),
            env=_safe_subprocess_env(),
            shell=False,
        )
        if comp.returncode != 0:
            return (comp.stderr or comp.stdout or "Compilation failed.")[:MAX_OUTPUT_CHARS], []
    except subprocess.TimeoutExpired:
        return "Java compilation timed out.", []

    outputs: List[Tuple[str, str, int]] = []
    for tc in test_cases:
        stdin_data = str(tc.get("input") or "")
        start = time.perf_counter()
        try:
            proc = subprocess.run(
                [java_bin, "-Xmx128m", "-cp", str(work_dir), class_name],
                input=stdin_data,
                capture_output=True,
                text=True,
                timeout=EXECUTION_TIMEOUT_SECONDS,
                cwd=str(work_dir),
                env=_safe_subprocess_env(),
                shell=False,
            )
            elapsed_ms = int((time.perf_counter() - start) * 1000)
            stdout = (proc.stdout or "")[:MAX_OUTPUT_CHARS]
            stderr = (proc.stderr or "")[:MAX_OUTPUT_CHARS]
            if proc.returncode != 0 and not stderr:
                stderr = f"Exited with status {proc.returncode}"
            outputs.append((stdout, stderr, elapsed_ms))
        except subprocess.TimeoutExpired:
            elapsed_ms = int((time.perf_counter() - start) * 1000)
            outputs.append(("", f"Time Limit Exceeded ({EXECUTION_TIMEOUT_SECONDS}s)", elapsed_ms))
    return None, outputs


def execute_against_test_cases(
    language: str,
    source_code: str,
    test_cases: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """Execute student code in an isolated sandbox against a list of test cases."""
    lang = (language or "").strip().lower()
    if lang not in ("python", "java"):
        return {
            "ok": False,
            "error": "Unsupported language. Choose Python or Java.",
            "execution_mode": "Rejected",
            "passed_count": 0,
            "total_count": len(test_cases),
            "results": [],
        }

    policy_error = _check_static_safety(lang, source_code)
    if policy_error:
        return {
            "ok": False,
            "error": policy_error,
            "execution_mode": "Blocked by Sandbox Policy",
            "passed_count": 0,
            "total_count": len(test_cases),
            "results": [
                {
                    "case_index": idx + 1,
                    "is_sample": bool(tc.get("is_sample", True)),
                    "input": str(tc.get("input") or ""),
                    "expected": str(tc.get("expected") or ""),
                    "actual": "",
                    "passed": False,
                    "execution_time_ms": 0,
                    "error": policy_error,
                }
                for idx, tc in enumerate(test_cases)
            ],
        }

    if not test_cases:
        test_cases = [{"input": "", "expected": "", "is_sample": True}]

    use_docker, docker_img = (False, "")
    if lang == "python":
        use_docker, docker_img = _docker_sandbox_available()

    execution_mode = (
        f"Docker Isolated Container ({docker_img})"
        if use_docker
        else "Isolated Subprocess Sandbox (Restricted Env & Timeout)"
    )

    results: List[Dict[str, Any]] = []
    passed_count = 0

    with tempfile.TemporaryDirectory(prefix="ps_sandbox_") as tmp_dir:
        work_dir = Path(tmp_dir)

        if lang == "java":
            compile_err, java_runs = _compile_and_run_java(work_dir, source_code, test_cases)
            if compile_err:
                return {
                    "ok": False,
                    "error": compile_err,
                    "execution_mode": execution_mode,
                    "passed_count": 0,
                    "total_count": len(test_cases),
                    "results": [
                        {
                            "case_index": idx + 1,
                            "is_sample": bool(tc.get("is_sample", True)),
                            "input": str(tc.get("input") or ""),
                            "expected": str(tc.get("expected") or ""),
                            "actual": "",
                            "passed": False,
                            "execution_time_ms": 0,
                            "error": compile_err,
                        }
                        for idx, tc in enumerate(test_cases)
                    ],
                }
            for idx, (tc, (stdout, stderr, elapsed_ms)) in enumerate(zip(test_cases, java_runs), start=1):
                expected = str(tc.get("expected") or "").strip()
                actual = stdout.strip()
                passed = (not stderr) and (actual == expected)
                if passed:
                    passed_count += 1
                results.append({
                    "case_index": idx,
                    "is_sample": bool(tc.get("is_sample", True)),
                    "input": str(tc.get("input") or ""),
                    "expected": expected,
                    "actual": actual,
                    "passed": passed,
                    "execution_time_ms": elapsed_ms,
                    "error": stderr,
                })
        else:
            for idx, tc in enumerate(test_cases, start=1):
                stdin_data = str(tc.get("input") or "")
                expected = str(tc.get("expected") or "").strip()
                stdout, stderr, elapsed_ms = _run_python_case(
                    work_dir, source_code, stdin_data, docker_image=docker_img if use_docker else ""
                )
                actual = stdout.strip()
                passed = (not stderr) and (actual == expected)
                if passed:
                    passed_count += 1
                results.append({
                    "case_index": idx,
                    "is_sample": bool(tc.get("is_sample", True)),
                    "input": stdin_data,
                    "expected": expected,
                    "actual": actual,
                    "passed": passed,
                    "execution_time_ms": elapsed_ms,
                    "error": stderr,
                })

    return {
        "ok": True,
        "error": None,
        "execution_mode": execution_mode,
        "passed_count": passed_count,
        "total_count": len(results),
        "results": results,
    }
