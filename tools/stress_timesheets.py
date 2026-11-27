"""Load generator for the hospital budget: many timesheets at the same time.

Two modes:

* ``rpc``   - every thread creates timesheets one by one over XML-RPC, like
              nurses saving the form at the end of a shift;
* ``batch`` - every thread posts batches to ``/hospital/api/timesheets`` like
              the turnstile integration, and re-sends some batches as the
              integration does after a timeout.

At the end the script compares the budget with the timesheets it holds.

    python tools/stress_timesheets.py --mode rpc --threads 20 --count 300
    python tools/stress_timesheets.py --mode batch --threads 10 --count 500

By default every run creates its own ward and budget. ``--budget ID`` loads an
existing budget instead: the staff is created in its department, and the budget
must cover days 1-28 of the current month.

Standard library only. Run it against a throwaway database.
"""

import argparse
import collections
import datetime
import http.cookiejar
import json
import random
import statistics
import threading
import time
import urllib.request
import xmlrpc.client
from concurrent.futures import ThreadPoolExecutor

STAFF_SIZE = 20
HOURLY_RATE = 100.0
BUDGET_AMOUNT = 10_000_000.0
BATCH_SIZE = 10
RESEND_SHARE = 0.1


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--url", default="http://localhost:8080")
    parser.add_argument("--db", default="hospital")
    parser.add_argument("--user", default="admin")
    parser.add_argument("--password", default="admin")
    parser.add_argument("--mode", choices=("rpc", "batch"), default="rpc")
    parser.add_argument("--threads", type=int, default=20)
    parser.add_argument("--count", type=int, default=300, help="timesheets to send")
    parser.add_argument("--budget", type=int, help="load this existing budget")
    return parser.parse_args()


class Odoo:
    """Tiny XML-RPC client; one ServerProxy per thread (they are not thread-safe)."""

    def __init__(self, args):
        self.args = args
        common = xmlrpc.client.ServerProxy(f"{args.url}/xmlrpc/2/common")
        self.uid = common.authenticate(args.db, args.user, args.password, {})
        if not self.uid:
            raise SystemExit("Authentication failed")
        self._local = threading.local()

    def call(self, model, method, *args, **kwargs):
        if not hasattr(self._local, "proxy"):
            self._local.proxy = xmlrpc.client.ServerProxy(
                f"{self.args.url}/xmlrpc/2/object", allow_none=True
            )
        return self._local.proxy.execute_kw(
            self.args.db, self.uid, self.args.password, model, method, list(args), kwargs
        )


def create_ward(odoo, run_id):
    """Create a ward and a budget big enough to never block a timesheet."""
    today = datetime.date.today()
    department_id = odoo.call("hr.department", "create", {"name": f"Stress ward {run_id}"})
    budget_id = odoo.call(
        "hospital.budget",
        "create",
        {
            "name": f"Stress budget {run_id}",
            "department_id": department_id,
            "date_from": str(today.replace(day=1)),
            "date_to": str(today.replace(day=28)),
            "amount": BUDGET_AMOUNT,
        },
    )
    return department_id, budget_id


def prepare(odoo, run_id, budget_id):
    """Staff of the budget's department; a new ward and budget unless one is given."""
    if budget_id:
        [budget] = odoo.call("hospital.budget", "read", [budget_id], fields=["department_id"])
        department_id = budget["department_id"][0]
    else:
        department_id, budget_id = create_ward(odoo, run_id)
    employee_ids = [
        odoo.call(
            "hr.employee",
            "create",
            {
                "name": f"Stress nurse {run_id}-{index}",
                "department_id": department_id,
                "hospital_hourly_rate": HOURLY_RATE,
                "barcode": f"{run_id}{index:03d}",
            },
        )
        for index in range(STAFF_SIZE)
    ]
    return employee_ids, budget_id


def timed(func):
    start = time.perf_counter()
    try:
        func()
        error = None
    except xmlrpc.client.Fault as fault:
        # the fault string is the server traceback, its last line names the error
        error = fault.faultString.strip().splitlines()[-1][:160]
    except Exception as exc:  # noqa: BLE001 - the error itself is the measurement
        error = str(exc).strip().splitlines()[-1][:160]
    return time.perf_counter() - start, error


def run_rpc(odoo, employee_ids, count, threads):
    day = datetime.date.today().replace(day=1)

    def create_one(index):
        return timed(
            lambda: odoo.call(
                "hospital.timesheet",
                "create",
                {
                    "employee_id": random.choice(employee_ids),
                    "date": str(day + datetime.timedelta(days=index % 28)),
                    "hours": 1,
                },
            )
        )

    with ThreadPoolExecutor(max_workers=threads) as pool:
        return list(pool.map(create_one, range(count)))


def json_session(args):
    """urllib opener with an authenticated Odoo session cookie."""
    opener = urllib.request.build_opener(
        urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar())
    )
    post_json(
        opener,
        f"{args.url}/web/session/authenticate",
        {"db": args.db, "login": args.user, "password": args.password},
    )
    return opener


def post_json(opener, url, params):
    body = json.dumps({"jsonrpc": "2.0", "method": "call", "params": params}).encode()
    request = urllib.request.Request(url, body, {"Content-Type": "application/json"})
    with opener.open(request, timeout=120) as response:
        payload = json.loads(response.read())
    if payload.get("error"):
        raise RuntimeError(payload["error"]["data"]["message"])
    return payload["result"]


def run_batch(args, run_id, count, threads):
    day = datetime.date.today().replace(day=1)
    entries = [
        {
            "event_id": f"{run_id}-{index}",
            "badge": f"{run_id}{index % STAFF_SIZE:03d}",
            "date": str(day + datetime.timedelta(days=index % 28)),
            "hours": 1,
        }
        for index in range(count)
    ]
    batches = [entries[i : i + BATCH_SIZE] for i in range(0, len(entries), BATCH_SIZE)]
    # The integration re-sends a batch when it gets no answer in time
    batches += random.sample(batches, int(len(batches) * RESEND_SHARE))
    local = threading.local()

    def send(batch):
        if not hasattr(local, "opener"):
            local.opener = json_session(args)
        return timed(
            lambda: post_json(
                local.opener, f"{args.url}/hospital/api/timesheets", {"entries": batch}
            )
        )

    with ThreadPoolExecutor(max_workers=threads) as pool:
        return list(pool.map(send, batches))


def report(results, wall_time):
    latencies = sorted(latency for latency, _error in results)
    errors = collections.Counter(error for _latency, error in results if error)
    print(f"\nrequests: {len(results)}  ok: {len(results) - sum(errors.values())}")
    print(f"wall time: {wall_time:.1f} s")
    print(
        f"latency  p50: {statistics.median(latencies):.2f} s"
        f"  p95: {latencies[int(len(latencies) * 0.95) - 1]:.2f} s"
        f"  max: {latencies[-1]:.2f} s"
    )
    for error, number in errors.most_common(10):
        print(f"  {number:>4} x {error}")


def check_consistency(odoo, budget_id, expected_events):
    [budget] = odoo.call("hospital.budget", "read", [budget_id], fields=["spent_amount"])
    timesheets = odoo.call(
        "hospital.timesheet",
        "search_read",
        [("budget_id", "=", budget_id)],
        fields=["cost", "external_id"],
    )
    total_cost = sum(timesheet["cost"] for timesheet in timesheets)
    events = collections.Counter(t["external_id"] for t in timesheets if t["external_id"])
    duplicates = sum(number - 1 for number in events.values() if number > 1)
    print("\nconsistency")
    print(f"  timesheets in the budget: {len(timesheets)}")
    print(f"  budget spent_amount:      {budget['spent_amount']:.2f}")
    print(f"  sum of timesheet costs:   {total_cost:.2f}")
    print(f"  drift:                    {budget['spent_amount'] - total_cost:.2f}")
    if expected_events:
        print(f"  events sent (unique):     {expected_events}")
        print(f"  events lost:              {expected_events - len(events)}")
        print(f"  duplicated events:        {duplicates}")


def main():
    args = parse_args()
    run_id = random.randint(100, 999)
    odoo = Odoo(args)
    employee_ids, budget_id = prepare(odoo, run_id, args.budget)
    print(f"run {run_id}: budget {budget_id}, {len(employee_ids)} employees, mode {args.mode}")

    start = time.perf_counter()
    if args.mode == "rpc":
        results = run_rpc(odoo, employee_ids, args.count, args.threads)
        expected_events = 0
    else:
        results = run_batch(args, run_id, args.count, args.threads)
        expected_events = args.count
    report(results, time.perf_counter() - start)
    check_consistency(odoo, budget_id, expected_events)


if __name__ == "__main__":
    main()
