# Load test: simulates N students browsing at once (course list, catalog, calendar).
# Logs in ONCE (login is rate-limited per IP) and shares the token, so this measures
# API + DB capacity, not the login limiter.
#
#   pip install locust
#   $env:LT_EMAIL="student@example.com"; $env:LT_PASSWORD="..."
#   locust -f scripts/loadtest.py --host http://localhost:8000 --headless -u 50 -r 5 -t 60s --csv benchmarks/load_50
#
# Run it for -u 10, 25, 50, 100 and compare the CSVs: capacity is the user count where
# the failure rate rises above ~1% or the 95th percentile passes ~2s.
import os
import requests
from locust import HttpUser, task, between, events

TOKEN = None


@events.test_start.add_listener
def _login(environment, **_):
    global TOKEN
    r = requests.post(
        environment.host.rstrip("/") + "/api/auth/login",
        json={"email": os.environ["LT_EMAIL"], "password": os.environ["LT_PASSWORD"]},
        timeout=30,
    )
    r.raise_for_status()
    TOKEN = r.json()["access_token"]


class Student(HttpUser):
    wait_time = between(1, 3)  # think time between clicks, like a real user

    def on_start(self):
        self.client.headers["Authorization"] = f"Bearer {TOKEN}"

    @task(3)
    def courses(self):
        self.client.get("/api/courses/all", name="/courses/all")

    @task(2)
    def calendar(self):
        self.client.get("/api/calendar/me", name="/calendar/me")

    @task(1)
    def catalog(self):
        self.client.get("/api/courses/catalog", name="/courses/catalog")
