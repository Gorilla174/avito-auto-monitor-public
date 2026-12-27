from __future__ import annotations

import json
import logging
import os
import sqlite3
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable

API_ROOT = "https://api.github.com"
POLL_SECONDS = 20
STOP = threading.Event()
THREAD: threading.Thread | None = None


def _request(url: str, token: str | None = None, payload: dict | None = None):
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "TaskPilot-AI-command-bridge",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method="POST" if data is not None else "GET")
    with urllib.request.urlopen(req, timeout=20) as response:
        raw = response.read().decode("utf-8")
        return json.loads(raw) if raw else {}


def _cursor_get(db_path: Path) -> int | None:
    with sqlite3.connect(db_path, timeout=20) as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS command_bridge_state (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        row = conn.execute("SELECT value FROM command_bridge_state WHERE key='last_comment_id'").fetchone()
        return int(row[0]) if row else None


def _cursor_set(db_path: Path, value: int) -> None:
    with sqlite3.connect(db_path, timeout=20) as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS command_bridge_state (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        conn.execute(
            "INSERT INTO command_bridge_state(key,value) VALUES('last_comment_id',?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (str(value),),
        )
        conn.commit()


def _comments(repo: str, issue: int, token: str) -> list[dict]:
    url = f"{API_ROOT}/repos/{repo}/issues/{issue}/comments?per_page=100&sort=created&direction=asc"
    result = _request(url, token)
    return result if isinstance(result, list) else []


def _post_comment(repo: str, issue: int, token: str, body: str) -> None:
    _request(f"{API_ROOT}/repos/{repo}/issues/{issue}/comments", token, {"body": body[:6000]})


def _worker(
    db_path: Path,
    repo: str,
    issue: int,
    owner: str,
    token: str,
    handler: Callable[[str], str],
) -> None:
    # First launch establishes a baseline: old public discussion is never executed.
    initialized = _cursor_get(db_path) is not None
    while not STOP.is_set():
        try:
            comments = _comments(repo, issue, token)
            if not initialized:
                latest = max((int(c.get("id", 0)) for c in comments), default=0)
                _cursor_set(db_path, latest)
                initialized = True
            else:
                last_id = _cursor_get(db_path) or 0
                for comment in comments:
                    comment_id = int(comment.get("id", 0))
                    if comment_id <= last_id:
                        continue
                    author = ((comment.get("user") or {}).get("login") or "")
                    body = (comment.get("body") or "").strip()
                    # Advance cursor even for unauthorized comments to avoid repeated reads.
                    _cursor_set(db_path, comment_id)
                    last_id = comment_id
                    if author != owner or not body.startswith("/"):
                        continue
                    try:
                        result = handler(body)
                    except Exception:
                        logging.exception("TaskPilot command failed")
                        result = "Команда завершилась ошибкой. Подробности сохранены в журнале сервера."
                    try:
                        _post_comment(repo, issue, token, f"**TaskPilot**\n\n{result}")
                    except Exception:
                        logging.exception("Could not publish TaskPilot command result")
        except Exception:
            logging.exception("TaskPilot GitHub command bridge polling failed")
        STOP.wait(POLL_SECONDS)


def start_command_bridge(handler: Callable[[str], str]) -> bool:
    global THREAD
    token = os.getenv("TASKPILOT_GITHUB_TOKEN", "").strip()
    repo = os.getenv("TASKPILOT_GITHUB_REPO", "Gorilla174/avito-auto-monitor-public").strip()
    owner = os.getenv("TASKPILOT_GITHUB_COMMAND_OWNER", "Gorilla174").strip()
    issue_raw = os.getenv("TASKPILOT_GITHUB_ISSUE", "19").strip()
    db_path = Path(os.getenv("TASKPILOT_DB", str(Path(__file__).resolve().parents[1] / "taskpilot.sqlite3")))
    if not token:
        logging.warning("TaskPilot GitHub command bridge disabled: TASKPILOT_GITHUB_TOKEN is not configured")
        return False
    if not repo or "/" not in repo or not owner or not issue_raw.isdigit():
        logging.error("TaskPilot GitHub command bridge configuration is invalid")
        return False
    if THREAD and THREAD.is_alive():
        return True
    STOP.clear()
    THREAD = threading.Thread(
        target=_worker,
        args=(db_path, repo, int(issue_raw), owner, token, handler),
        daemon=True,
        name="taskpilot-github-bridge",
    )
    THREAD.start()
    logging.info("TaskPilot GitHub command bridge started for %s#%s", repo, issue_raw)
    return True


def stop_command_bridge() -> None:
    STOP.set()
    if THREAD:
        THREAD.join(timeout=3)
