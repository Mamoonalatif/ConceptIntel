"""Optional Apache Airflow DAG for ConceptIntel's scheduled work.

NOT required to run the app: today the same jobs run inside the API process (a daemon thread
for the daily automation, FastAPI BackgroundTasks for uploads). Use this when the web process
should only serve requests and scheduled work needs retries, history and alerting.

How it plugs in (no new endpoints, no extra auth surface): the Airflow worker has the backend
code on its PYTHONPATH and the same environment variables as the API (DATABASE_URL, GEMINI_API_KEY,
NEO4J_*, ...), and calls the existing job functions directly. Both are idempotent and the daily job
is advisory-locked, so a retry or an overlap with the in-process scheduler cannot duplicate work.
When you move to Airflow, set AUTOMATION_ENABLED=false on the API so the thread doesn't also run.

Install:  pip install apache-airflow   (run on Linux/WSL/Docker - Airflow does not run natively on Windows)
Deploy:   copy this file into $AIRFLOW_HOME/dags and set  PYTHONPATH=<repo>/backend
"""
from datetime import datetime, timedelta

from airflow import DAG
from airflow.operators.python import ExternalPythonOperator

# Interpreter of the backend's own virtualenv (see airflow/Dockerfile). Outside Docker, point this at
# your backend venv's python. The callables below run there, so they import the app lazily.
BACKEND_PYTHON = "/home/airflow/backend-venv/bin/python"

DEFAULT_ARGS = {"owner": "conceptintel", "retries": 2, "retry_delay": timedelta(minutes=5)}


def _daily_automation():
    """Per-course teacher automation (weekly content from the schedule, etc.). Returns a summary for the log."""
    from app.automation.scheduler import run_once
    results = run_once()
    return None if results is None else {str(k): len(v.get("created", [])) for k, v in results.items()}


def _send_reminders():
    """Meeting / exam / assignment-due / spaced-review reminders due in the next 24 h."""
    from app.database.connection import SessionLocal
    from app.notifications.reminders import run_reminder_pass
    db = SessionLocal()
    try:
        return run_reminder_pass(db)
    finally:
        db.close()


with DAG(
    dag_id="conceptintel_daily_automation",
    default_args=DEFAULT_ARGS,
    start_date=datetime(2026, 1, 1),
    schedule="0 6 * * *",          # 06:00 every day (matches AUTOMATION_RUN_HOUR's default)
    catchup=False,
    max_active_runs=1,
    tags=["conceptintel"],
) as daily:
    ExternalPythonOperator(task_id="teacher_automation", python=BACKEND_PYTHON, python_callable=_daily_automation,
                           expect_airflow=False)

with DAG(
    dag_id="conceptintel_reminders",
    default_args=DEFAULT_ARGS,
    start_date=datetime(2026, 1, 1),
    schedule="*/30 * * * *",       # every 30 minutes
    catchup=False,
    max_active_runs=1,
    tags=["conceptintel"],
) as reminders:
    ExternalPythonOperator(task_id="send_due_reminders", python=BACKEND_PYTHON, python_callable=_send_reminders,
                           expect_airflow=False)
