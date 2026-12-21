# Metrics Collector & Query Engine
import time
from typing import Dict, Any, List, Optional
from prometheus_client import CollectorRegistry
from simulator.services.runner import InProcessCluster

class MetricsCollector:
    def __init__(self, cluster: Optional[InProcessCluster] = None):
        self.cluster = cluster

    def set_cluster(self, cluster: InProcessCluster) -> None:
        self.cluster = cluster

    def query_service_metrics(self, service_name: str) -> Dict[str, Any]:
        if not self.cluster:
            return {"error": "Cluster not bound"}
        service_map = self.cluster.get_service_map()
        if service_name not in service_map:
            return {"error": f"Unknown service: {service_name}"}
        
        service_obj = service_map[service_name]
        
        # Synchronize active fault gauge before collecting
        active_count = len(service_obj.fault_injector.get_active_faults())
        service_obj.active_faults_gauge.labels(service=service_name).set(active_count)

        metric_families = list(service_obj.registry.collect())
        parsed_metrics: Dict[str, Any] = {
            "service": service_name,
            "timestamp": time.time(),
            "counters": {},
            "histograms": {},
            "gauges": {}
        }
        
        for family in metric_families:
            for sample in family.samples:
                name = sample.name
                labels = sample.labels
                val = sample.value
                
                if family.type == "counter":
                    parsed_metrics["counters"][name] = {"value": val, "labels": labels}
                elif family.type == "gauge":
                    parsed_metrics["gauges"][name] = {"value": val, "labels": labels}
                elif family.type == "histogram":
                    if name not in parsed_metrics["histograms"]:
                        parsed_metrics["histograms"][name] = []
                    parsed_metrics["histograms"][name].append({"value": val, "labels": labels})
                    
        return parsed_metrics

    def _samples(self, service_name: str):
        svc = self.cluster.get_service_map().get(service_name) if self.cluster else None
        if svc is None:
            return None
        # keep the simulator-internal gauge current for legacy callers (never read by agent tools)
        svc.active_faults_gauge.labels(service=service_name).set(len(svc.fault_injector.get_active_faults()))
        return [(fam.type, smp.name, smp.labels, smp.value) for fam in svc.registry.collect() for smp in fam.samples]

    @staticmethod
    def _hist_quantile(buckets, q: float) -> float:
        # buckets: sorted [(le, cumulative_count)], same interpolation idea as PromQL histogram_quantile
        if not buckets or buckets[-1][1] == 0:
            return 0.0
        rank, prev_le, prev_c = q * buckets[-1][1], 0.0, 0.0
        for le, c in buckets:
            if c >= rank:
                if le == float("inf"):
                    return prev_le
                return prev_le + (le - prev_le) * ((rank - prev_c) / (c - prev_c) if c > prev_c else 0.0)
            prev_le, prev_c = le, c
        return prev_le

    def calculate_service_health_stats(self, service_name: str) -> Dict[str, Any]:
        """Aggregates every labelset (the old parser kept only the last one per sample name)."""
        if not self.cluster:
            return {"error": "Cluster not bound"}
        samples = self._samples(service_name)
        if samples is None:
            return {"error": f"Unknown service: {service_name}"}
        total = errors = cpu = active = 0.0
        queue_depth = None
        sums: Dict[str, float] = {}
        counts: Dict[str, float] = {}
        buckets: Dict[str, Dict[float, float]] = {}
        for _type, name, labels, val in samples:
            if name == "http_requests_total":
                total += val
                if str(labels.get("status_code", "200"))[0] in "45":
                    errors += val
            elif name == "service_cpu_seconds_total":
                cpu += val
            elif name == "active_faults_count":
                active = val
            elif name == "queue_backlog_depth":
                queue_depth = max(queue_depth or 0.0, val)
            elif name.endswith("_sum"):
                sums[name[:-4]] = sums.get(name[:-4], 0.0) + val
            elif name.endswith("_count"):
                counts[name[:-6]] = counts.get(name[:-6], 0.0) + val
            elif name.endswith("_bucket"):
                b = buckets.setdefault(name[:-7], {})
                le = float(labels["le"])
                b[le] = b.get(le, 0.0) + val

        def mean_ms(h):
            return round(sums.get(h, 0.0) / counts[h] * 1000.0, 2) if counts.get(h) else 0.0

        def p95_ms(h):
            return round(self._hist_quantile(sorted(buckets.get(h, {}).items()), 0.95) * 1000.0, 2)

        return {
            "service": service_name,
            "total_requests": total,
            "error_requests": errors,
            "error_rate": round(errors / total, 4) if total else 0.0,
            "p95_latency_ms": p95_ms("http_request_duration_seconds"),
            "cpu_ms_per_request": round(cpu * 1000.0 / total, 2) if total else 0.0,
            "db_query_mean_ms": mean_ms("db_query_duration_seconds"),
            "db_query_count": counts.get("db_query_duration_seconds", 0.0),
            "dependency_p95_ms": p95_ms("dependency_duration_seconds"),
            **({"queue_depth": queue_depth} if queue_depth is not None else {}),
            # simulator-internal; kept for legacy callers, never used by agent tools or verification
            "active_faults": active,
        }
