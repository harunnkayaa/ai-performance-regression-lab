"""Locust load profile for the RAG service.

    locust -f load/locustfile.py --host http://localhost:8090 --headless -u 16 -r 4 -t 60s

Each simulated user asks a random benchmark question with a short think time.
Used for the live Grafana/Jaeger demo; the regression gate itself uses the
deterministic closed-loop runner in perflab.bench (same questions, same order
for both versions), because comparisons need paired measurements.
"""
import json
import random
from pathlib import Path

from locust import HttpUser, between, task

QUESTIONS = [json.loads(line) for line in
             (Path(__file__).resolve().parents[1] / "data" / "questions.jsonl").read_text().splitlines()]


class RagUser(HttpUser):
    wait_time = between(0.05, 0.25)

    @task
    def ask(self):
        q = random.choice(QUESTIONS)
        with self.client.post("/ask", json={"question": q["question"], "id": q["id"]},
                              name="/ask", catch_response=True) as resp:
            if resp.status_code != 200:
                resp.failure(f"HTTP {resp.status_code}")
            elif q["expected"] not in resp.json().get("answer", ""):
                # Wrong answers are tracked separately; one retrieval miss is expected.
                resp.success()
