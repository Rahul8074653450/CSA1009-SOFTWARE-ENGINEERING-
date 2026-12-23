"""Docker availability, persistent volume storage, and application health inspection."""

from contextlib import closing
import json
import os
import shutil
import sqlite3
import subprocess
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from integrations.db_migrations import ensure_data_directories

BASE_DIR = Path(__file__).resolve().parent.parent

DOCKER_COMMANDS = {
    "build": "docker build -t proctorsecure .",
    "start": 'docker run -d --name proctorsecure-app -p 5000:5000 -v "${PWD}/database:/app/database" -v "${PWD}/data:/app/data" -v "${PWD}/diagrams:/app/diagrams" proctorsecure',
    "stop": "docker stop proctorsecure-app",
    "compose_up": "docker compose up -d --build",
    "compose_down": "docker compose down",
}


def _run_docker_readonly(args: List[str], timeout: int = 4) -> Dict[str, Any]:
    """Execute a fixed read-only Docker CLI query without shell expansion."""
    docker_bin = shutil.which("docker")
    if not docker_bin:
        return {"ok": False, "stdout": "", "stderr": "Docker CLI is not installed in PATH."}

    try:
        proc = subprocess.run(
            [docker_bin] + args,
            capture_output=True,
            text=True,
            timeout=timeout,
            shell=False,
        )
        return {
            "ok": proc.returncode == 0,
            "stdout": (proc.stdout or "").strip(),
            "stderr": (proc.stderr or "").strip(),
        }
    except subprocess.TimeoutExpired:
        return {"ok": False, "stdout": "", "stderr": "Docker command timed out."}
    except OSError as exc:
        return {"ok": False, "stdout": "", "stderr": str(exc)}


def _dir_stats(path: Path) -> Dict[str, Any]:
    if not path.exists():
        return {"exists": False, "file_count": 0, "size_kb": 0.0}
    files = [p for p in path.rglob("*") if p.is_file()]
    total_bytes = sum(p.stat().st_size for p in files)
    return {
        "exists": True,
        "file_count": len(files),
        "size_kb": round(total_bytes / 1024.0, 2),
    }


def get_storage_and_logs_summary(
    get_conn: Optional[Callable[[], sqlite3.Connection]] = None,
    db_path: Optional[Path] = None,
) -> Dict[str, Any]:
    dirs = ensure_data_directories()
    resolved_db = db_path or (BASE_DIR / "database" / "proctorsecure.db")
    db_size_kb = round(resolved_db.stat().st_size / 1024.0, 2) if resolved_db.exists() else 0.0

    table_counts: Dict[str, int] = {}
    db_healthy = False
    if get_conn is not None and resolved_db.exists():
        try:
            with closing(get_conn()) as conn:
                for tbl in (
                    "users", "students", "faculty", "examinations",
                    "exam_questions", "programming_questions",
                    "exam_submissions", "programming_submissions",
                    "examination_results", "alerts", "tasks",
                ):
                    try:
                        table_counts[tbl] = int(conn.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0])
                    except sqlite3.Error:
                        table_counts[tbl] = 0
            db_healthy = True
        except sqlite3.Error:
            db_healthy = False

    log_file = dirs["logs"] / "proctorsecure.log"
    recent_log_lines: List[str] = []
    if log_file.exists():
        try:
            recent_log_lines = log_file.read_text(encoding="utf-8", errors="replace").splitlines()[-25:]
        except OSError:
            recent_log_lines = []

    return {
        "in_container": Path("/.dockerenv").exists(),
        "database_path": str(resolved_db),
        "database_exists": resolved_db.exists(),
        "database_healthy": db_healthy,
        "database_size_kb": db_size_kb,
        "table_counts": table_counts,
        "volumes": {
            "database": _dir_stats(resolved_db.parent),
            "data_submissions": _dir_stats(dirs["submissions"]),
            "data_results": _dir_stats(dirs["examination_results"]),
            "data_reports": _dir_stats(dirs["reports"]),
            "data_logs": _dir_stats(dirs["logs"]),
            "diagrams": _dir_stats(BASE_DIR / "diagrams"),
        },
        "recent_log_lines": recent_log_lines,
    }


def get_docker_status(
    get_conn: Optional[Callable[[], sqlite3.Connection]] = None,
    db_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Inspect real local Docker CLI, engine daemon, image, container, and persistent volume status."""
    files_present = {
        "Dockerfile": (BASE_DIR / "Dockerfile").exists(),
        ".dockerignore": (BASE_DIR / ".dockerignore").exists(),
        "docker-compose.yml": (BASE_DIR / "docker-compose.yml").exists(),
    }

    version_res = _run_docker_readonly(["--version"])
    cli_available = version_res["ok"]
    cli_version = version_res["stdout"] if cli_available else "Not Installed"

    engine_running = False
    engine_message = "Docker CLI not found on this host."
    images: List[Dict[str, str]] = []
    containers: List[Dict[str, str]] = []
    container_status = "Docker Engine Not Running"

    if cli_available:
        info_res = _run_docker_readonly(["info", "--format", "{{.ServerVersion}}"])
        if info_res["ok"]:
            engine_running = True
            engine_message = f"Docker Engine running (Server v{info_res['stdout']})"

            img_res = _run_docker_readonly(["images", "proctorsecure", "--format", "{{json .}}"])
            if img_res["ok"] and img_res["stdout"]:
                for line in img_res["stdout"].splitlines():
                    try:
                        item = json.loads(line)
                        images.append({
                            "repository": item.get("Repository", ""),
                            "tag": item.get("Tag", ""),
                            "id": item.get("ID", ""),
                            "size": item.get("Size", ""),
                            "created": item.get("CreatedSince", ""),
                        })
                    except ValueError:
                        pass

            ps_res = _run_docker_readonly([
                "ps", "-a", "--filter", "name=proctorsecure", "--format", "{{json .}}"
            ])
            if ps_res["ok"] and ps_res["stdout"]:
                for line in ps_res["stdout"].splitlines():
                    try:
                        item = json.loads(line)
                        containers.append({
                            "name": item.get("Names", ""),
                            "image": item.get("Image", ""),
                            "state": item.get("State", ""),
                            "status": item.get("Status", ""),
                            "ports": item.get("Ports", ""),
                        })
                    except ValueError:
                        pass

            if containers:
                container_status = f"{containers[0]['state'].capitalize()} ({containers[0]['status']})"
            elif images:
                container_status = "Image Built (Container Not Created)"
            else:
                container_status = "Image Not Built Yet"
        else:
            engine_running = False
            engine_message = info_res["stderr"] or "Docker Desktop / Engine daemon is not running."
            container_status = "Docker Engine Stopped"

    storage_info = get_storage_and_logs_summary(get_conn=get_conn, db_path=db_path)

    return {
        "cli_available": cli_available,
        "cli_version": cli_version,
        "engine_running": engine_running,
        "engine_message": engine_message,
        "image_name": "proctorsecure",
        "container_name": "proctorsecure-app",
        "container_status": container_status,
        "application_port": int(os.environ.get("FLASK_PORT", "5000")),
        "files_present": files_present,
        "images": images,
        "containers": containers,
        "commands": DOCKER_COMMANDS,
        "storage": storage_info,
    }
