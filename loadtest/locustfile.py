"""The simulated students. run.py starts this; it passes two file names and the plan in the environment."""

import json
import os
import random
import uuid
from collections import Counter

import gevent
from locust import FastHttpUser, between, constant, constant_throughput, events, task
from locust.exception import StopUser

WORLD = json.loads(open(os.environ["LOADTEST_WORLD"], encoding="utf-8").read())
USERS = WORLD["users"]  # how many of each class below
outcomes = Counter()


class Student(FastHttpUser):
    abstract = True

    def send(self, method, path, name, **body):
        """Send a request. A 409 ("full") is a normal answer; only server errors and lost requests fail."""
        with self.client.request(
            method, path, name=name, json=body or None, catch_response=True
        ) as response:
            if response.status_code == 0 or response.status_code >= 500:
                response.failure(f"HTTP {response.status_code}")
            else:
                response.success()
            outcomes[f"{name} {response.status_code}"] += 1
            return response

    def register(self, name, student, offering):
        return self.send("POST", "/registrations", name, student_id=student, offering_id=offering)

    def ask_to_trade(self, student, holds, wants):
        return self.send(
            "POST", "/swap-requests", "trade", student_id=student,
            from_offering_id=holds, to_offering_id=wants, idempotency_key=uuid.uuid4().hex,
        )


class Sniper(Student):
    """Keeps refreshing one popular class, about once a second, until a seat comes free."""

    fixed_count = USERS.get("Sniper", 0)
    wait_time = between(0.5, 1.5)

    def on_start(self):
        self.me = WORLD["snipers"].pop()

    @task
    def refresh(self):
        if self.register("snipe", self.me["student"], self.me["wants"]).status_code == 201:
            raise StopUser


class Pair(Student):
    """Two students who agreed to swap seats, at a random moment of the run."""

    abstract = True
    wait_time = constant(0)

    @task
    def swap_once(self):
        a, b = WORLD["pairs"].pop()
        gevent.sleep(random.uniform(1, WORLD["spread"]))
        self.swap(a, b)
        outcomes["pairs finished"] += 1
        raise StopUser

    def both(self, action, a, b):
        gevent.joinall([gevent.spawn(action, a, b), gevent.spawn(action, b, a)], raise_error=True)


class ManualPair(Pair):
    """The WhatsApp way: both drop, a pause, then each registers for the other's class."""

    fixed_count = USERS.get("ManualPair", 0)

    def swap(self, a, b):
        self.both(lambda me, _: self.send("DELETE", f"/registrations/{me['registration']}", "drop"), a, b)
        gevent.sleep(WORLD["pause"])
        self.both(lambda me, other: self.register("grab", me["student"], other["holds"]), a, b)


class SwapPair(Pair):
    """The SeatSwap way: both send a trade request."""

    fixed_count = USERS.get("SwapPair", 0)

    def swap(self, a, b):
        self.both(lambda me, other: self.ask_to_trade(me["student"], me["holds"], other["holds"]), a, b)


class Trader(Student):
    """A pair that swaps seats back and forth as fast as the server answers."""

    fixed_count = USERS.get("Trader", 0)
    wait_time = constant(0)

    def on_start(self):
        a, b = WORLD["pairs"].pop()
        self.students = a["student"], b["student"]
        self.classes = a["holds"], b["holds"]

    @task
    def swap(self):
        x, y = self.classes
        first = self.ask_to_trade(self.students[0], x, y)
        second = self.ask_to_trade(self.students[1], y, x)
        if first.status_code != 201 or second.status_code != 201 or second.json()["status"] != "executed":
            outcomes["trade not executed"] += 1
            raise StopUser
        outcomes["trades executed"] += 1
        self.classes = y, x


class Newcomer(Student):
    """New students registering for a class with free seats, one a second."""

    fixed_count = USERS.get("Newcomer", 0)
    wait_time = constant_throughput(1)

    @task
    def join(self):
        self.register("register", WORLD["newcomers"].pop(), WORLD["open_class"])


@events.test_stop.add_listener
def save(environment, **_):
    requests = {
        entry.name: {
            "count": entry.num_requests,
            "failures": entry.num_failures,
            "per_second": round(entry.total_rps, 1),
            **{f"p{p}_ms": entry.get_response_time_percentile(p / 100) for p in (50, 95, 99)},
        }
        for entry in environment.stats.entries.values()
    }
    crashes = [str(e["msg"]) for e in environment.runner.exceptions.values()]
    with open(os.environ["LOADTEST_RESULT"], "w", encoding="utf-8") as file:
        json.dump({"requests": requests, "outcomes": outcomes, "crashes": crashes}, file)
