from __future__ import annotations

import json
import logging
import os
import sqlite3
import threading
import urllib.request
from pathlib import Path
from typing import Callable

API_ROOT = "https://api.github.com"
POLL_SECONDS = 70  # Stay below GitHub's unauthenticated REST API rate limit.
STOP = threading.Event()
THREAD: threading.Thread | None = None


def _request(url: str):
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "TaskPilot-AI-command-bridge",
    }
    req = urllib.request.Request(url, headers=headers, method="GET")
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


def _comments(repo: str, issue: int) -> list[dict]:
    # Fetch the newest 100 comments. Sorting locally ensures commands are processed in order.
    url = f"{API_ROOT}/repos/{repo}/issues/{issue}/comments?per_page=100&sort=created&direction=desc"
    result = _request(url)
    return result if isinstance(result, list) else []


def _worker(
    db_path: Path,
    repo: str,
    issue: int,
    owner: str,
    handler: Callable[[str], str],
    notifier: Callable[[str], None],
) -> None:
    # First launch establishes a baseline: old public discussion is never executed.
    initialized = _cursor_get(db_path) is not None
    while not STOP.is_set():
        try:
            comments = _comments(repo, issue)
            if not initialized:
                latest = max((int(c.get("id", 0)) for c in comments), default=0)
                _cursor_set(db_path, latest)
                initialized = True
                logging.info("TaskPilot command bridge initialized at comment %s", latest)
            else:
                last_id = _cursor_get(db_path) or 0
                new_comments = sorted(
                    (c for c in comments if int(c.get("id", 0)) > last_id),
                    key=lambda c: int(c.get("id", 0)),
                )
                for comment in new_comments:
                    comment_id = int(comment.get("id", 0))
                    author = ((comment.get("user") or {}).get("login") or "")
                    body = (comment.get("body") or "").strip()
                    # Advance cursor even for unauthorized comments to avoid repeated reads.
                    _cursor_set(db_path, comment_id)
                    if author != owner or not body.startswith("/"):
                        continue
                    try:
                        result = handler(body)
                    except Exception:
                        logging.exception("TaskPilot command failed")
                        result = "Команда завершилась ошибкой. Подробности сохранены в журнале сервера."
                    try:
                        notifier(f"TaskPilot — GitHub Issue #{issue}\nКоманда: {body[:300]}\n\n{result}")
                    except Exception:
                        logging.exception("Could not send TaskPilot command result to Telegram")
        except Exception:
            logging.exception("TaskPilot GitHub command bridge polling failed")
        STOP.wait(POLL_SECONDS)


def start_command_bridge(
    handler: Callable[[str], str],
    notifier: Callable[[str], None],
) -> bool:
    global THREAD
    repo = os.getenv("TASKPILOT_GITHUB_REPO", "Gorilla174/avito-auto-monitor-public").strip()
    owner = os.getenv("TASKPILOT_GITHUB_COMMAND_OWNER", "Gorilla174").strip()
    issue_raw = os.getenv("TASKPILOT_GITHUB_ISSUE", "19").strip()
    db_path = Path(os.getenv("TASKPILOT_DB", str(Path(__file__).resolve().parents[1] / "taskpilot.sqlite3")))
    if not repo or "/" not in repo or not owner or not issue_raw.isdigit():
        logging.error("TaskPilot GitHub command bridge configuration is invalid")
        return False
    if THREAD and THREAD.is_alive():
        return True
    STOP.clear()
    THREAD = threading.Thread(
        target=_worker,
        args=(db_path, repo, int(issue_raw), owner, handler, notifier),
        daemon=True,
        name="taskpilot-github-bridge",
    )
    THREAD.start()
    logging.info("TaskPilot GitHub command bridge started for %s#%s (read-only public API)", repo, issue_raw)
    return True


def stop_command_bridge() -> None:
    STOP.set()
    if THREAD:
        THREAD.join(timeout=3)
