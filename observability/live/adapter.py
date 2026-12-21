# Live Prometheus Telemetry Adapter & Normalizer
import time
from typing import Dict, Any, List, Optional
from observability.models import NormalizedEvidence, EvidenceSource, EvidenceType
from observability.live.client import PrometheusLiveClient

class LiveTelemetryNormalizer:
    @staticmethod
    def normalize_prometheus_metric(
        service: str,
        metric_name: str,
        metric_value: float,
        unit: str = "",
        query: str = "",
        raw_data: Optional[Dict[str, Any]] = None,
        timestamp: Optional[float] = None
    ) -> NormalizedEvidence:
        ts = timestamp or time.time()
        unit_str = f" {unit}".rstrip()
        summary = f"Live Prometheus metric {metric_name} on {service}: {metric_value}{unit_str}"
        payload = {
            "service": service,
            "metric": metric_name,
            "value": metric_value,
            "unit": unit,
            "timestamp": ts,
            **(raw_data or {})
        }
        return NormalizedEvidence.create(
            source=EvidenceSource.METRICS,
            evidence_type=EvidenceType.METRIC_SERIES,
            summary=summary,
            data=payload,
            query=query or f"prometheus.query(service={service},metric={metric_name})",
            collector="PrometheusLiveCollector",
            reliability=0.99,
            timestamp=ts
        )

class LivePrometheusAdapter:
    def __init__(self, client: Optional[PrometheusLiveClient] = None):
        self.client = client or PrometheusLiveClient()

    is_live_telemetry = True

    def calculate_service_health_stats(self, service: str) -> Dict[str, Any]:
        """Only metrics Prometheus actually returned; a missing metric stays missing (no invented defaults)."""
        m = self.client.query_service_metrics(service)
        out: Dict[str, Any] = {"service": service, "is_live_telemetry": True}
        for k in ("total_requests", "error_requests", "error_rate", "p95_latency_ms", "cpu_ms_per_request",
                  "db_query_mean_ms", "db_query_count"):
            if k in m:
                out[k] = m[k]
        if "error_rate" not in out and m.get("total_requests") and "error_requests" in m:
            out["error_rate"] = round(m["error_requests"] / m["total_requests"], 4)
        return out

    def query_service_metrics(self, service: str) -> Dict[str, Any]:
        metrics = self.client.query_service_metrics(service)
        return {
            "service": service,
            "gauges": {
                "active_faults_count": {"value": metrics.get("active_faults_count", 0.0)},
                "cpu_burn_ms": {"value": metrics.get("cpu_burn_ms", 0.0)},
                "cpu_utilization": {"value": metrics.get("cpu_utilization", 0.15)}
            },
            "counters": {
                "requests_total": {"value": metrics.get("total_requests", 0.0)},
                "errors_total": {"value": metrics.get("error_requests", 0.0)}
            },
            "is_live_telemetry": True
        }

    def scrape_service_evidence(self, service: str) -> List[NormalizedEvidence]:
        stats = self.calculate_service_health_stats(service)
        units = {"error_rate": "ratio", "total_requests": "count", "p95_latency_ms": "ms", "cpu_ms_per_request": "ms"}
        return [LiveTelemetryNormalizer.normalize_prometheus_metric(
                    service=service, metric_name=k, metric_value=stats[k], unit=u,
                    query=f"prometheus.query(service={service},metric={k})")
                for k, u in units.items() if k in stats]
