# The service list and error counts run on every investigation step, so they must not read a site's whole log history.
import time

from agent.runtime.store import RCAIStore
from integrations.env_store import EnvironmentStore


def test_service_list_and_error_counts_do_not_read_old_logs():
    store = RCAIStore(":memory:")
    envs, now = EnvironmentStore(store), time.time()

    def log(n, service, age, severity="INFO"):
        return {"fingerprint": str(n), "ts": now - age, "severity": severity, "service": service, "message": "m", "source": "t"}

    names = ["shop", "auth", "payments"]
    envs.insert_logs("a", [log(i, names[i % 3], 7200 + i) for i in range(6000)])
    envs.insert_logs("a", [log("x", "shop", 10, "ERROR"), log("y", "shop", 5), log("z", "auth", 5, "FATAL")])
    envs.insert_logs("b", [log(1, "other", 5, "ERROR")])

    ticks = []
    store._conn.set_progress_handler(lambda: ticks.append(1), 1000)  # called once per 1000 database steps
    assert envs.services("a") == ["auth", "payments", "shop"]
    assert envs.log_stats("a", now - 900) == [{"service": "auth", "total": 1, "errors": 1}, {"service": "shop", "total": 2, "errors": 1}]
    assert len(ticks) <= 1
    assert envs.services("b") == ["other"] and envs.services("missing") == []
