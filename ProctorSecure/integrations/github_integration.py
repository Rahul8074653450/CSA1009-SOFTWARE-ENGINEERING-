"""GitHub REST API v3 integration for ProctorSecure source & submission versioning."""

import base64
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

from integrations.config_store import get_env_value, sanitize_error_message

REQUEST_TIMEOUT_SECONDS = 12
GITHUB_API_BASE = "https://api.github.com"

GIT_WORKFLOW_COMMANDS = [
    {
        "title": "1. Git Initialization",
        "purpose": "Initialize a new local Git repository in the ProctorSecure project folder.",
        "command": "git init",
    },
    {
        "title": "2. Stage Project Files (Git Add)",
        "purpose": "Stage modified and new source files while respecting .gitignore (.env excluded).",
        "command": "git add .",
    },
    {
        "title": "3. Record Snapshot (Git Commit)",
        "purpose": "Commit staged changes with a clear, descriptive engineering commit message.",
        "command": 'git commit -m "Upgrade ProctorSecure SE platform"',
    },
    {
        "title": "4. Create Feature Branch (Branching)",
        "purpose": "Isolate new module development on a dedicated feature branch before merging.",
        "command": "git checkout -b feature/programming-exams",
    },
    {
        "title": "5. Push to Remote (Git Push)",
        "purpose": "Publish local commits to the remote GitHub repository branch.",
        "command": "git push -u origin main",
    },
    {
        "title": "6. Synchronize Updates (Git Pull)",
        "purpose": "Fetch and merge the latest changes from the remote GitHub repository.",
        "command": "git pull origin main",
    },
    {
        "title": "7. Inspect Version History",
        "purpose": "Review compact commit history and branch graph across the project.",
        "command": "git log --oneline --graph --decorate -n 15",
    },
]


def get_github_config() -> Dict[str, Any]:
    username = get_env_value("GITHUB_USERNAME")
    owner = get_env_value("GITHUB_OWNER")
    repo = get_env_value("GITHUB_REPO")
    branch = get_env_value("GITHUB_BRANCH", "main") or "main"
    sub_owner = get_env_value("GITHUB_SUBMISSIONS_OWNER") or owner
    sub_repo = get_env_value("GITHUB_SUBMISSIONS_REPO") or repo
    sub_path = (get_env_value("GITHUB_SUBMISSIONS_PATH", "ProctorSecure-Submissions") or "ProctorSecure-Submissions").strip("/")
    token = get_env_value("GITHUB_TOKEN")
    configured = bool(owner and repo and token)
    return {
        "username": username,
        "owner": owner,
        "repo": repo,
        "branch": branch,
        "submissions_owner": sub_owner,
        "submissions_repo": sub_repo,
        "submissions_path": sub_path,
        "has_token": bool(token),
        "configured": configured,
    }


def validate_github_inputs(username: str, owner: str, repo: str) -> Optional[str]:
    slug_re = re.compile(r"^[A-Za-z0-9._-]+$")
    if username and not slug_re.match(username.strip()):
        return "GitHub username contains invalid characters."
    if not (owner or "").strip() or not slug_re.match(owner.strip()):
        return "Repository owner is required and must be a valid GitHub handle."
    if not (repo or "").strip() or not slug_re.match(repo.strip()):
        return "Repository name is required and must be a valid GitHub repository name."
    return None


def _github_request(
    path: str,
    method: str = "GET",
    payload: Optional[Dict[str, Any]] = None,
) -> Tuple[bool, Any, Dict[str, str], Optional[str]]:
    token = get_env_value("GITHUB_TOKEN")
    if not token:
        return False, None, {}, "GitHub Personal Access Token is not configured."

    url = f"{GITHUB_API_BASE}{path}"
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "ProctorSecure-SE-Platform",
    }
    body_bytes = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        body_bytes = json.dumps(payload).encode("utf-8")

    req = urllib.request.Request(url, data=body_bytes, headers=headers, method=method)

    try:
        with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT_SECONDS) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            resp_headers = {k.lower(): v for k, v in resp.headers.items()}
            data = json.loads(raw) if raw else {}
            return True, data, resp_headers, None
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace") if exc.fp else ""
        detail = ""
        try:
            detail = str((json.loads(body)).get("message") or "")
        except ValueError:
            detail = body[:200]

        if exc.code == 401:
            msg = "GitHub authentication failed (401). Verify your Personal Access Token."
        elif exc.code == 403:
            msg = f"GitHub access forbidden or rate-limited (403): {detail}"
        elif exc.code == 404:
            msg = "GitHub repository or path not found (404). Check owner, repository name, and token scope."
        else:
            msg = f"GitHub API returned HTTP {exc.code}: {detail or exc.reason}"
        return False, None, {}, sanitize_error_message(msg, [token])
    except urllib.error.URLError as exc:
        return False, None, {}, sanitize_error_message(
            f"Unable to reach GitHub API ({exc.reason}).",
            [token],
        )
    except TimeoutError:
        return False, None, {}, "GitHub API request timed out after 12 seconds."
    except Exception as exc:
        return False, None, {}, sanitize_error_message(f"Unexpected GitHub error: {exc}", [token])


def test_github_connection() -> Dict[str, Any]:
    cfg = get_github_config()
    if not cfg["configured"]:
        return {
            "connected": False,
            "status": "Not Connected",
            "message": "Repository owner, repository name, and Personal Access Token are required.",
        }

    owner = urllib.parse.quote(cfg["owner"], safe="")
    repo = urllib.parse.quote(cfg["repo"], safe="")
    ok, data, _, err = _github_request(f"/repos/{owner}/{repo}")
    if not ok:
        return {
            "connected": False,
            "status": "Connection Failed",
            "message": err or "Unable to connect to repository.",
        }

    return {
        "connected": True,
        "status": "Connected",
        "message": f"Connected to {data.get('full_name')} (branch: {data.get('default_branch', 'main')}).",
        "full_name": data.get("full_name"),
    }


def _extract_last_page_count(link_header: str, fallback_len: int) -> int:
    if not link_header:
        return fallback_len
    match = re.search(r'[?&]page=(\d+)>;\s*rel="last"', link_header)
    if match:
        return int(match.group(1))
    return fallback_len


def get_github_dashboard_data(subpath: str = "") -> Dict[str, Any]:
    cfg = get_github_config()
    if not cfg["configured"]:
        return {
            "configured": False,
            "connected": False,
            "status": "Not Connected",
            "error": None,
            "config": cfg,
            "git_commands": GIT_WORKFLOW_COMMANDS,
        }

    owner = urllib.parse.quote(cfg["owner"], safe="")
    repo = urllib.parse.quote(cfg["repo"], safe="")

    ok_repo, repo_data, _, err_repo = _github_request(f"/repos/{owner}/{repo}")
    if not ok_repo:
        return {
            "configured": True,
            "connected": False,
            "status": "Connection Failed",
            "error": err_repo,
            "config": cfg,
            "git_commands": GIT_WORKFLOW_COMMANDS,
        }

    ok_branches, branches_data, _, _ = _github_request(f"/repos/{owner}/{repo}/branches?per_page=100")
    branches = []
    if ok_branches and isinstance(branches_data, list):
        for b in branches_data:
            branches.append({
                "name": b.get("name", ""),
                "protected": bool(b.get("protected")),
                "sha": ((b.get("commit") or {}).get("sha") or "")[:7],
            })

    ok_commits, commits_data, _, _ = _github_request(f"/repos/{owner}/{repo}/commits?per_page=15")
    commits = []
    if ok_commits and isinstance(commits_data, list):
        for c in commits_data:
            commit_obj = c.get("commit") or {}
            author_obj = commit_obj.get("author") or {}
            commits.append({
                "sha": (c.get("sha") or "")[:7],
                "full_sha": c.get("sha") or "",
                "message": (commit_obj.get("message") or "").splitlines()[0],
                "author": author_obj.get("name") or "Unknown",
                "date": (author_obj.get("date") or "")[:19].replace("T", " "),
                "url": c.get("html_url") or repo_data.get("html_url"),
            })

    ok_count, count_data, count_headers, _ = _github_request(f"/repos/{owner}/{repo}/commits?per_page=1")
    commit_count = len(commits)
    if ok_count and isinstance(count_data, list):
        commit_count = _extract_last_page_count(count_headers.get("link", ""), len(count_data))

    ok_issues, issues_data, _, _ = _github_request(f"/repos/{owner}/{repo}/issues?state=open&per_page=20")
    issues = []
    if ok_issues and isinstance(issues_data, list):
        for item in issues_data:
            if "pull_request" in item:
                continue
            issues.append({
                "number": item.get("number"),
                "title": item.get("title") or "",
                "state": item.get("state") or "open",
                "user": ((item.get("user") or {}).get("login")) or "",
                "created_at": (item.get("created_at") or "")[:10],
                "url": item.get("html_url") or "",
            })

    clean_subpath = "/".join(seg for seg in (subpath or "").strip("/").split("/") if seg and seg != "..")
    encoded_path = "/".join(urllib.parse.quote(seg, safe="") for seg in clean_subpath.split("/")) if clean_subpath else ""
    contents_endpoint = f"/repos/{owner}/{repo}/contents/{encoded_path}" if encoded_path else f"/repos/{owner}/{repo}/contents"
    ok_contents, contents_data, _, err_contents = _github_request(contents_endpoint)

    files = []
    if ok_contents and isinstance(contents_data, list):
        sorted_items = sorted(contents_data, key=lambda x: (x.get("type") != "dir", (x.get("name") or "").lower()))
        for item in sorted_items:
            files.append({
                "name": item.get("name") or "",
                "path": item.get("path") or "",
                "type": item.get("type") or "file",
                "size": item.get("size") or 0,
                "url": item.get("html_url") or "",
            })

    visibility = "Private" if repo_data.get("private") else "Public"
    if repo_data.get("visibility"):
        visibility = str(repo_data["visibility"]).capitalize()

    return {
        "configured": True,
        "connected": True,
        "status": "Connected",
        "error": None,
        "config": cfg,
        "repository": {
            "name": repo_data.get("name") or cfg["repo"],
            "full_name": repo_data.get("full_name") or f"{cfg['owner']}/{cfg['repo']}",
            "description": repo_data.get("description") or "No repository description provided.",
            "default_branch": repo_data.get("default_branch") or "main",
            "visibility": visibility,
            "updated_at": (repo_data.get("pushed_at") or repo_data.get("updated_at") or "")[:19].replace("T", " "),
            "html_url": repo_data.get("html_url") or f"https://github.com/{cfg['owner']}/{cfg['repo']}",
            "open_issues_count": len(issues),
            "raw_open_issues_count": repo_data.get("open_issues_count", len(issues)),
            "branch_count": len(branches),
            "commit_count": commit_count,
        },
        "branches": branches,
        "commits": commits,
        "issues": issues,
        "files": files,
        "current_path": clean_subpath,
        "contents_error": err_contents if not ok_contents else None,
        "git_commands": GIT_WORKFLOW_COMMANDS,
    }


def _sanitize_slug(raw: str, fallback: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", (raw or "").strip()).strip("-.")
    return cleaned[:48] or fallback


def build_submission_repo_path(exam_id: int, registration_number: str, question_id: int, language: str) -> str:
    cfg = get_github_config()
    ext = "py" if language == "python" else "java"
    reg_slug = _sanitize_slug(registration_number, "Student")
    prefix = cfg["submissions_path"]
    base = f"Examination-{int(exam_id):03d}/Student-{reg_slug}/Question-{int(question_id):03d}.{ext}"
    return f"{prefix}/{base}" if prefix else base


def commit_student_submission(
    exam_id: int,
    registration_number: str,
    student_name: str,
    question_id: int,
    language: str,
    source_code: str,
) -> Dict[str, Any]:
    """Commit a student's programming submission to the configured GitHub submissions path."""
    cfg = get_github_config()
    sub_owner = cfg["submissions_owner"]
    sub_repo = cfg["submissions_repo"]
    branch = cfg["branch"] or "main"
    repo_path = build_submission_repo_path(exam_id, registration_number, question_id, language)

    if not (sub_owner and sub_repo and cfg["has_token"]):
        return {
            "committed": False,
            "status": "Local Only (GitHub Not Configured)",
            "repo_full_name": "",
            "branch": branch,
            "file_path": repo_path,
            "commit_sha": "",
            "commit_url": "",
            "message": "GitHub is not configured. Submission saved locally only.",
        }

    owner_q = urllib.parse.quote(sub_owner, safe="")
    repo_q = urllib.parse.quote(sub_repo, safe="")
    encoded_path = "/".join(urllib.parse.quote(seg, safe="") for seg in repo_path.split("/"))
    api_path = f"/repos/{owner_q}/{repo_q}/contents/{encoded_path}"

    # Look up existing file SHA if updating an earlier submission
    existing_sha = None
    ok_get, existing_data, _, _ = _github_request(f"{api_path}?ref={urllib.parse.quote(branch, safe='')}")
    if ok_get and isinstance(existing_data, dict) and existing_data.get("sha"):
        existing_sha = existing_data["sha"]

    commit_msg = (
        f"Submission: Exam-{int(exam_id):03d} | {registration_number} ({student_name}) | "
        f"Q{int(question_id):03d} [{language}]"
    )
    payload: Dict[str, Any] = {
        "message": commit_msg[:180],
        "content": base64.b64encode((source_code or "").encode("utf-8")).decode("ascii"),
        "branch": branch,
    }
    if existing_sha:
        payload["sha"] = existing_sha

    ok_put, put_data, _, err_put = _github_request(api_path, method="PUT", payload=payload)
    if not ok_put or not isinstance(put_data, dict):
        return {
            "committed": False,
            "status": "Local Saved (GitHub Sync Failed)",
            "repo_full_name": f"{sub_owner}/{sub_repo}",
            "branch": branch,
            "file_path": repo_path,
            "commit_sha": "",
            "commit_url": "",
            "message": err_put or "GitHub commit failed.",
        }

    commit_obj = put_data.get("commit") or {}
    content_obj = put_data.get("content") or {}
    commit_sha = commit_obj.get("sha") or ""
    commit_url = commit_obj.get("html_url") or content_obj.get("html_url") or ""

    if not commit_sha:
        return {
            "committed": False,
            "status": "Local Saved (GitHub Response Unverified)",
            "repo_full_name": f"{sub_owner}/{sub_repo}",
            "branch": branch,
            "file_path": repo_path,
            "commit_sha": "",
            "commit_url": "",
            "message": "GitHub API did not return a verified commit SHA.",
        }

    return {
        "committed": True,
        "status": "Committed",
        "repo_full_name": f"{sub_owner}/{sub_repo}",
        "branch": branch,
        "file_path": repo_path,
        "commit_sha": commit_sha,
        "commit_url": commit_url,
        "commit_message": commit_msg,
        "message": f"Committed to {sub_owner}/{sub_repo} ({commit_sha[:7]}).",
    }


def get_file_commit_history(file_path: str, owner: str = "", repo: str = "") -> Dict[str, Any]:
    """Fetch commit version history for a specific submission file on GitHub."""
    cfg = get_github_config()
    target_owner = owner or cfg["submissions_owner"]
    target_repo = repo or cfg["submissions_repo"]
    if not (target_owner and target_repo and cfg["has_token"] and file_path):
        return {"ok": False, "commits": [], "error": "GitHub is not configured."}

    owner_q = urllib.parse.quote(target_owner, safe="")
    repo_q = urllib.parse.quote(target_repo, safe="")
    path_q = urllib.parse.quote(file_path, safe="")
    ok, data, _, err = _github_request(f"/repos/{owner_q}/{repo_q}/commits?path={path_q}&per_page=20")
    if not ok or not isinstance(data, list):
        return {"ok": False, "commits": [], "error": err or "Unable to fetch commit history."}

    history = []
    for item in data:
        commit_obj = item.get("commit") or {}
        author_obj = commit_obj.get("author") or {}
        history.append({
            "sha": item.get("sha") or "",
            "short_sha": (item.get("sha") or "")[:7],
            "message": (commit_obj.get("message") or "").splitlines()[0],
            "author": author_obj.get("name") or "ProctorSecure",
            "date": (author_obj.get("date") or "")[:19].replace("T", " "),
            "url": item.get("html_url") or "",
        })
    return {"ok": True, "commits": history, "error": None}


def get_file_content_at_commit(file_path: str, ref: str, owner: str = "", repo: str = "") -> Dict[str, Any]:
    """Retrieve historical file source code at a given GitHub commit SHA."""
    cfg = get_github_config()
    target_owner = owner or cfg["submissions_owner"]
    target_repo = repo or cfg["submissions_repo"]
    if not (target_owner and target_repo and cfg["has_token"] and file_path and ref):
        return {"ok": False, "content": "", "error": "GitHub is not configured."}

    owner_q = urllib.parse.quote(target_owner, safe="")
    repo_q = urllib.parse.quote(target_repo, safe="")
    encoded_path = "/".join(urllib.parse.quote(seg, safe="") for seg in file_path.split("/"))
    ref_q = urllib.parse.quote(ref, safe="")
    ok, data, _, err = _github_request(f"/repos/{owner_q}/{repo_q}/contents/{encoded_path}?ref={ref_q}")
    if not ok or not isinstance(data, dict):
        return {"ok": False, "content": "", "error": err or "Unable to retrieve file version."}

    raw_b64 = (data.get("content") or "").replace("\n", "")
    try:
        decoded = base64.b64decode(raw_b64).decode("utf-8", errors="replace")
    except Exception:
        decoded = ""
    return {"ok": True, "content": decoded, "error": None}
