"""
Нагрузочный сценарий АСТРА (.full-review T-M9).

Запуск против поднятого стека (не в CI на каждый PR — вручную или по ночам):

    pip install locust==2.32.4
    locust -f loadtests/locustfile.py --host https://localhost \
           --headless -u 20 -r 5 -t 2m --csv loadtests/result

Учётные записи: по умолчанию демо-пользователи (DEMO_DATA=true). Свои —
LOCUST_ACCOUNTS="email1:пароль1,email2:пароль2". API ограничивает 300
запросов в минуту на пользователя: учётных записей должно быть достаточно,
иначе в отчёте появятся 429 (ограничение работает, это не сбой).

Бюджет (проверяется в конце прогона, код выхода 1 при нарушении):
    p95 < 500 мс для чтения и записи, 0 ответов 5xx.
"""
import itertools
import os
import random
from datetime import date

import urllib3
from locust import HttpUser, between, events, task

urllib3.disable_warnings()  # самоподписанный сертификат стенда

DEFAULT_ACCOUNTS = "admin@astra.local:testpass123,zootech@astra.local:testpass123,vet@astra.local:testpass123"
ACCOUNTS = itertools.cycle(
    tuple(pair.split(":", 1)) for pair in os.environ.get("LOCUST_ACCOUNTS", DEFAULT_ACCOUNTS).split(",")
)
P95_BUDGET_MS = int(os.environ.get("LOCUST_P95_MS", "500"))
# LOCUST_WRITE=0 — только чтение (стенд с данными, которые нельзя засорять)
WRITE = os.environ.get("LOCUST_WRITE", "1") != "0"


class FarmUser(HttpUser):
    """Сотрудник хозяйства: смотрит стадо, открывает карточки, вносит взвешивания."""

    wait_time = between(1, 3)

    def on_start(self):
        self.client.verify = False
        email, password = next(ACCOUNTS)
        resp = self.client.post("/api/auth/login/", json={"email": email, "password": password}, name="login")
        resp.raise_for_status()
        self.client.headers["Authorization"] = f"Bearer {resp.json()['access']}"
        self.role = email.split("@")[0]
        animals = self.client.get("/api/animals/?page_size=100", name="/api/animals/").json()
        self.animal_ids = [a["id"] for a in animals.get("results", [])]

    @task(5)
    def list_animals(self):
        self.client.get("/api/animals/", name="/api/animals/")

    @task(3)
    def search_animals(self):
        self.client.get(f"/api/animals/?search={random.choice('АБВ12')}", name="/api/animals/?search")

    @task(3)
    def animal_card(self):
        if self.animal_ids:
            self.client.get(f"/api/animals/{random.choice(self.animal_ids)}/", name="/api/animals/[id]/")

    @task(2)
    def weighings(self):
        self.client.get("/api/weighings/", name="/api/weighings/")

    @task(1)
    def analytics(self):
        self.client.get("/api/analytics/herd/", name="/api/analytics/herd/")

    @task(2)
    def add_weighing(self):
        if not WRITE or self.role not in ("admin", "zootech") or not self.animal_ids:
            return
        self.client.post("/api/weighings/", name="POST /api/weighings/", json={
            "animal": random.choice(self.animal_ids),
            "event_date": date.today().isoformat(),
            "weight": round(random.uniform(30, 600), 1),
        })


SERVER_ERRORS = {"count": 0}


@events.request.add_listener
def count_server_errors(response=None, **kwargs):
    if response is not None and getattr(response, "status_code", 0) >= 500:
        SERVER_ERRORS["count"] += 1


@events.quitting.add_listener
def check_budget(environment, **kwargs):
    """Нарушение бюджета → код выхода 1 (для ночного прогона)."""
    problems = []
    for entry in environment.stats.entries.values():
        if entry.name == "login" or not entry.num_requests:
            continue
        p95 = entry.get_response_time_percentile(0.95)
        if p95 > P95_BUDGET_MS:
            problems.append(f"{entry.method} {entry.name}: p95 {p95:.0f} мс > {P95_BUDGET_MS}")
    if SERVER_ERRORS["count"]:
        problems.append(f"ответов 5xx: {SERVER_ERRORS['count']}")
    for line in problems:
        print("BUDGET FAIL:", line)
    print("BUDGET OK" if not problems else f"BUDGET: нарушений {len(problems)}")
    if problems:
        environment.process_exit_code = 1
