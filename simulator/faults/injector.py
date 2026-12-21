# Thread-Safe Fault Injector Interceptor
import time
import random
import threading
from typing import Dict, Optional, List
from simulator.faults.models import FaultConfig, FaultType

class FaultInjector:
    def __init__(self, service_name: str):
        self.service_name = service_name
        self._lock = threading.Lock()
        self._active_faults: Dict[FaultType, FaultConfig] = {}

    def set_fault(self, fault: FaultConfig) -> None:
        with self._lock:
            if fault.enabled:
                self._active_faults[fault.fault_type] = fault
            else:
                self._active_faults.pop(fault.fault_type, None)

    def clear_faults(self) -> None:
        with self._lock:
            self._active_faults.clear()

    def get_active_faults(self) -> List[FaultConfig]:
        with self._lock:
            return list(self._active_faults.values())

    def apply_pre_request_faults(self) -> Optional[int]:
        # Returns HTTP error status code if error fault triggers, else None
        with self._lock:
            faults = list(self._active_faults.values())

        for fault in faults:
            if not fault.enabled:
                continue

            # Injected latency
            if fault.latency_ms > 0:
                time.sleep(fault.latency_ms / 1000.0)

            # CPU Burn simulation
            if fault.cpu_burn_ms > 0:
                # burn CPU time (not wall time) so the fault means the same thing on a loaded machine
                end_cpu = time.thread_time() + (fault.cpu_burn_ms / 1000.0)
                while time.thread_time() < end_cpu:
                    pass

            # Error injection
            if fault.error_rate > 0:
                if random.random() < fault.error_rate:
                    return int(fault.parameters.get("http_status", 500))

        return None

    def error_signature(self, version: str) -> str:
        """The error text a real service with this failure would log. Scenarios may override it
        (parameters.error_message) to plant misleading logs for adversarial tests."""
        with self._lock:
            faults = list(self._active_faults.values())
        for f in faults:
            if f.parameters.get("error_message"):
                return str(f.parameters["error_message"])
            p = f.parameters
            if f.fault_type == FaultType.DATABASE_REGRESSION:
                if p.get("pool_exhausted"):
                    return "sqlalchemy.exc.TimeoutError: QueuePool limit of size 20 overflow 0 reached, connection timed out"
                if p.get("connection_timeout"):
                    return "psycopg2.OperationalError: could not connect to server: Connection timed out (db-primary:5432)"
                if p.get("lock_contention"):
                    return "psycopg2.errors.LockNotAvailable: canceling statement due to lock timeout"
                return "psycopg2.errors.QueryCanceled: canceling statement due to statement timeout"
            if f.fault_type == FaultType.BAD_DEPLOYMENT:
                return f"Unhandled exception in request handler: TypeError: 'NoneType' object is not subscriptable (build {version})"
            if f.fault_type == FaultType.DEPENDENCY_LATENCY:
                return "httpx.ReadTimeout: upstream partner gateway did not respond within 2000ms"
            if f.fault_type == FaultType.RESOURCE_SATURATION:
                if p.get("memory_leak"):
                    return "MemoryError: worker process exceeded heap limit"
                if p.get("fd_exhaustion"):
                    return "OSError: [Errno 24] Too many open files"
                return "WorkerTimeout: request exceeded worker budget while CPU throttled"
            if f.fault_type == FaultType.QUEUE_BACKLOG:
                return "ConsumerLagWarning: consumer group lag exceeds threshold, messages piling up in backlog"
        return "Internal Server Error"

    def queue_backlog(self) -> int:
        with self._lock:
            for f in self._active_faults.values():
                if f.enabled and f.fault_type == FaultType.QUEUE_BACKLOG:
                    return int(f.parameters.get("backlog_depth", 5000))
        return 0

    def get_db_delay_seconds(self) -> float:
        with self._lock:
            for fault in self._active_faults.values():
                if fault.enabled and fault.fault_type == FaultType.DATABASE_REGRESSION:
                    return fault.db_query_delay_ms / 1000.0
        return 0.0
