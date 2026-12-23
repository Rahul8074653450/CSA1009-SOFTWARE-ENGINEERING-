"""Jira Cloud REST API v3 integration for ProctorSecure."""

import base64
import json
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

from integrations.config_store import get_env_value, sanitize_error_message

REQUEST_TIMEOUT_SECONDS = 10

PROCTORSECURE_DEV_TASKS = [
    {
        "title": "Admin Authentication",
        "issue_type": "Task",
        "priority": "High",
        "description": (
            "Implement secure administrator login, session cookies (HttpOnly, SameSite), "
            "password hashing, and role-based route protection."
        ),
    },
    {
        "title": "Student Management",
        "issue_type": "Task",
        "priority": "High",
        "description": (
            "Provide administrator CRUD workflows to register student accounts, validate "
            "credentials, and manage enrolled student records in SQLite."
        ),
    },
    {
        "title": "Examination Management",
        "issue_type": "Task",
        "priority": "High",
        "description": (
            "Enable scheduling, editing, starting, ending, and tracking examination lifecycles "
            "(Scheduled, Active, Completed)."
        ),
    },
    {
        "title": "Question Management",
        "issue_type": "Task",
        "priority": "Medium",
        "description": (
            "Allow administrators to attach multiple-choice questions, four options, marks, "
            "and correct answers before starting an examination."
        ),
    },
    {
        "title": "Public Examination Link",
        "issue_type": "Task",
        "priority": "High",
        "description": (
            "Generate cryptographically random public examination URLs using secrets.token_urlsafe "
            "for direct student access when exams become Active."
        ),
    },
    {
        "title": "Automatic Result Evaluation",
        "issue_type": "Task",
        "priority": "High",
        "description": (
            "Automatically grade student MCQ submissions against stored answer keys and persist "
            "total scores without manual intervention."
        ),
    },
    {
        "title": "Webcam Surveillance",
        "issue_type": "Task",
        "priority": "High",
        "description": (
            "Capture real-time webcam video via OpenCV, detect faces with Haar Cascade classifiers, "
            "and stream annotated JPEG frames to the Live Surveillance console."
        ),
    },
    {
        "title": "Alert Management",
        "issue_type": "Task",
        "priority": "Medium",
        "description": (
            "Trigger cooldown-throttled alerts for no-face or multiple-face anomalies and expose "
            "an invigilator Alert Management review panel."
        ),
    },
    {
        "title": "Examination Result Management",
        "issue_type": "Task",
        "priority": "Medium",
        "description": (
            "Display per-examination student submission records, registration numbers, obtained marks, "
            "and submission timestamps for administrators."
        ),
    },
    {
        "title": "Software Testing",
        "issue_type": "Task",
        "priority": "High",
        "description": (
            "Build automated Python unittest verification covering authentication, exam workflows, "
            "automatic scoring, webcam analysis, and alert generation."
        ),
    },
    {
        "title": "Docker Deployment",
        "issue_type": "Task",
        "priority": "Medium",
        "description": (
            "Containerize ProctorSecure using Dockerfile, .dockerignore, and docker-compose.yml "
            "with persistent SQLite volume mounting on port 5000."
        ),
    },
]


def get_jira_config() -> Dict[str, Any]:
    base_url = get_env_value("JIRA_BASE_URL").rstrip("/")
    email = get_env_value("JIRA_EMAIL")
    token = get_env_value("JIRA_API_TOKEN")
    project_key = get_env_value("JIRA_PROJECT_KEY").upper()
    configured = bool(base_url and email and token and project_key)
    return {
        "base_url": base_url,
        "email": email,
        "has_token": bool(token),
        "project_key": project_key,
        "configured": configured,
    }


def validate_jira_inputs(base_url: str, email: str, project_key: str) -> Optional[str]:
    clean_url = (base_url or "").strip().rstrip("/")
    if not clean_url:
        return "Jira Cloud URL is required."
    parsed = urllib.parse.urlparse(clean_url)
    if parsed.scheme != "https" or not parsed.netloc:
        return "Jira Cloud URL must be a valid https:// URL (e.g. https://your-domain.atlassian.net)."
    if not (email or "").strip() or "@" not in email:
        return "A valid Jira account email is required."
    clean_key = (project_key or "").strip().upper()
    if not clean_key or not clean_key.replace("_", "").isalnum() or len(clean_key) > 20:
        return "Jira project key must be 1-20 alphanumeric characters (e.g. PROJ)."
    return None


def _jira_request(
    method: str,
    path: str,
    payload: Optional[Dict[str, Any]] = None,
) -> Tuple[bool, Any, Optional[str]]:
    base_url = get_env_value("JIRA_BASE_URL").rstrip("/")
    email = get_env_value("JIRA_EMAIL")
    token = get_env_value("JIRA_API_TOKEN")

    if not (base_url and email and token):
        return False, None, "Jira credentials are not configured."

    parsed = urllib.parse.urlparse(base_url)
    if parsed.scheme != "https" or not parsed.netloc:
        return False, None, "Configured Jira URL must use https://."

    auth_bytes = f"{email}:{token}".encode("utf-8")
    auth_header = "Basic " + base64.b64encode(auth_bytes).decode("ascii")

    url = f"{base_url}{path}"
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {
        "Authorization": auth_header,
        "Accept": "application/json",
    }
    if data is not None:
        headers["Content-Type"] = "application/json"

    req = urllib.request.Request(url, data=data, headers=headers, method=method)

    try:
        with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT_SECONDS) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            if not raw:
                return True, {}, None
            return True, json.loads(raw), None
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace") if exc.fp else ""
        detail = ""
        try:
            err_json = json.loads(body)
            msgs = err_json.get("errorMessages") or []
            errs = err_json.get("errors") or {}
            if msgs:
                detail = "; ".join(str(m) for m in msgs)
            elif errs:
                detail = "; ".join(f"{k}: {v}" for k, v in errs.items())
        except ValueError:
            detail = body[:200]

        if exc.code == 401:
            msg = "Jira authentication failed (401). Check your Jira email and API token."
        elif exc.code == 403:
            msg = "Jira access forbidden (403). Verify account permissions for this project."
        elif exc.code == 404:
            msg = f"Jira resource not found (404). Verify Jira URL and project key. {detail}".strip()
        else:
            msg = f"Jira API returned HTTP {exc.code}: {detail or exc.reason}"
        return False, None, sanitize_error_message(msg, [token])
    except urllib.error.URLError as exc:
        return False, None, sanitize_error_message(
            f"Unable to reach Jira Cloud ({exc.reason}). Check internet connectivity and URL.",
            [token],
        )
    except TimeoutError:
        return False, None, "Jira API request timed out after 10 seconds."
    except Exception as exc:
        return False, None, sanitize_error_message(f"Unexpected Jira error: {exc}", [token])


def test_jira_connection() -> Dict[str, Any]:
    cfg = get_jira_config()
    if not cfg["configured"]:
        return {
            "connected": False,
            "status": "Not Connected",
            "message": "Jira URL, email, API token, and project key are required.",
        }

    ok_user, user_data, err_user = _jira_request("GET", "/rest/api/3/myself")
    if not ok_user:
        return {
            "connected": False,
            "status": "Connection Failed",
            "message": err_user or "Authentication failed.",
        }

    project_key = urllib.parse.quote(cfg["project_key"], safe="")
    ok_proj, proj_data, err_proj = _jira_request("GET", f"/rest/api/3/project/{project_key}")
    if not ok_proj:
        return {
            "connected": False,
            "status": "Connection Failed",
            "message": err_proj or f"Project '{cfg['project_key']}' could not be accessed.",
        }

    return {
        "connected": True,
        "status": "Connected",
        "message": (
            f"Connected as {user_data.get('displayName', cfg['email'])} "
            f"to project {proj_data.get('name', cfg['project_key'])} ({proj_data.get('key', cfg['project_key'])})."
        ),
        "project_name": proj_data.get("name", cfg["project_key"]),
        "project_key": proj_data.get("key", cfg["project_key"]),
    }


def _search_project_issues(project_key: str, max_results: int = 100) -> Tuple[bool, List[Dict[str, Any]], Optional[str]]:
    jql = f"project = {project_key} ORDER BY updated DESC"
    fields = ["summary", "status", "issuetype", "priority", "assignee", "updated", "created", "description"]

    # Prefer Jira Cloud's current /rest/api/3/search/jql endpoint, fall back to /rest/api/3/search
    params = urllib.parse.urlencode({
        "jql": jql,
        "maxResults": max_results,
        "fields": ",".join(fields),
    })
    ok, data, err = _jira_request("GET", f"/rest/api/3/search/jql?{params}")
    if not ok and err and "404" in err:
        ok, data, err = _jira_request(
            "POST",
            "/rest/api/3/search",
            {"jql": jql, "maxResults": max_results, "fields": fields},
        )
    if not ok:
        return False, [], err

    issues = data.get("issues", []) if isinstance(data, dict) else []
    return True, issues, None


def get_jira_dashboard_data() -> Dict[str, Any]:
    cfg = get_jira_config()
    if not cfg["configured"]:
        return {
            "configured": False,
            "connected": False,
            "status": "Not Connected",
            "error": None,
            "config": cfg,
            "predefined_tasks": PROCTORSECURE_DEV_TASKS,
        }

    project_key_safe = urllib.parse.quote(cfg["project_key"], safe="")
    ok_proj, proj_data, err_proj = _jira_request("GET", f"/rest/api/3/project/{project_key_safe}")
    if not ok_proj:
        return {
            "configured": True,
            "connected": False,
            "status": "Connection Failed",
            "error": err_proj,
            "config": cfg,
            "predefined_tasks": PROCTORSECURE_DEV_TASKS,
        }

    ok_issues, raw_issues, err_issues = _search_project_issues(cfg["project_key"])
    if not ok_issues:
        return {
            "configured": True,
            "connected": False,
            "status": "Connection Failed",
            "error": err_issues,
            "config": cfg,
            "predefined_tasks": PROCTORSECURE_DEV_TASKS,
        }

    # Fetch assignable users (best effort; permission may vary)
    ok_users, users_data, _ = _jira_request(
        "GET",
        f"/rest/api/3/user/assignable/search?project={project_key_safe}&maxResults=50",
    )
    assignable_users = []
    if ok_users and isinstance(users_data, list):
        for u in users_data:
            if u.get("accountId") and u.get("displayName"):
                assignable_users.append({
                    "accountId": u["accountId"],
                    "displayName": u["displayName"],
                })

    # Issue types available in project
    issue_types = [t.get("name") for t in (proj_data.get("issueTypes") or []) if t.get("name") and not t.get("subtask")]
    if not issue_types:
        issue_types = ["Task", "Story", "Bug"]

    todo_count = 0
    in_progress_count = 0
    done_count = 0
    formatted_issues = []

    for issue in raw_issues:
        fields = issue.get("fields") or {}
        status_obj = fields.get("status") or {}
        status_name = status_obj.get("name") or "Unknown"
        cat_key = ((status_obj.get("statusCategory") or {}).get("key") or "").lower()

        if cat_key == "done":
            done_count += 1
        elif cat_key == "indeterminate":
            in_progress_count += 1
        else:
            todo_count += 1

        assignee_obj = fields.get("assignee") or {}
        priority_obj = fields.get("priority") or {}
        issuetype_obj = fields.get("issuetype") or {}
        key = issue.get("key", "")

        formatted_issues.append({
            "key": key,
            "summary": fields.get("summary") or "",
            "issue_type": issuetype_obj.get("name") or "Task",
            "priority": priority_obj.get("name") or "Medium",
            "status": status_name,
            "status_category": cat_key,
            "assignee": assignee_obj.get("displayName") or "Unassigned",
            "updated": (fields.get("updated") or "")[:19].replace("T", " "),
            "browse_url": f"{cfg['base_url']}/browse/{key}" if key else cfg["base_url"],
        })

    return {
        "configured": True,
        "connected": True,
        "status": "Connected",
        "error": None,
        "config": cfg,
        "project": {
            "name": proj_data.get("name", cfg["project_key"]),
            "key": proj_data.get("key", cfg["project_key"]),
            "lead": ((proj_data.get("lead") or {}).get("displayName")) or "Project Lead",
            "url": f"{cfg['base_url']}/jira/software/projects/{cfg['project_key']}/boards",
        },
        "counts": {
            "total": len(formatted_issues),
            "todo": todo_count,
            "in_progress": in_progress_count,
            "done": done_count,
        },
        "issues": formatted_issues,
        "issue_types": issue_types,
        "priorities": ["Highest", "High", "Medium", "Low", "Lowest"],
        "assignable_users": assignable_users,
        "predefined_tasks": PROCTORSECURE_DEV_TASKS,
    }


def create_jira_issue(
    summary: str,
    description: str,
    issue_type: str = "Task",
    priority: str = "Medium",
    assignee_account_id: str = "",
) -> Tuple[bool, Optional[Dict[str, Any]], Optional[str]]:
    cfg = get_jira_config()
    if not cfg["configured"]:
        return False, None, "Jira is not configured."

    clean_summary = (summary or "").strip()
    if not clean_summary:
        return False, None, "Issue title is required."
    if len(clean_summary) > 250:
        return False, None, "Issue title must be 250 characters or fewer."

    clean_desc = (description or "").strip() or clean_summary
    fields: Dict[str, Any] = {
        "project": {"key": cfg["project_key"]},
        "summary": clean_summary,
        "issuetype": {"name": (issue_type or "Task").strip()},
        "description": {
            "type": "doc",
            "version": 1,
            "content": [
                {
                    "type": "paragraph",
                    "content": [{"type": "text", "text": clean_desc}],
                }
            ],
        },
    }

    if priority:
        fields["priority"] = {"name": priority.strip()}
    if assignee_account_id:
        fields["assignee"] = {"accountId": assignee_account_id.strip()}

    ok, data, err = _jira_request("POST", "/rest/api/3/issue", {"fields": fields})
    # Some Jira projects reject the priority field on create screen; retry cleanly without priority
    if not ok and priority and err and "priority" in err.lower():
        fields.pop("priority", None)
        ok, data, err = _jira_request("POST", "/rest/api/3/issue", {"fields": fields})

    if not ok:
        return False, None, err

    key = data.get("key", "")
    return True, {
        "key": key,
        "id": data.get("id", ""),
        "browse_url": f"{cfg['base_url']}/browse/{key}" if key else cfg["base_url"],
    }, None
