# Tool: query_db_metrics
import time
from typing import Optional, Dict, Any, Union
from tools.base import BaseTool, ToolResult, ToolExecutionStatus, ToolPermission
from observability.metrics.collector import MetricsCollector
from observability.live.adapter import LivePrometheusAdapter, LiveTelemetryNormalizer
from observability.models import NormalizedEvidence, EvidenceSource, EvidenceType
from backend.config import get_settings

class QueryDatabaseMetricsTool(BaseTool):
    name: str = "query_db_metrics"
    description: str = "Query database latency metrics and query execution histograms"
    permission_level: ToolPermission = ToolPermission.READ_ONLY
    cost_estimate: float = 1.0

    def __init__(self, metrics_collector: Optional[Union[MetricsCollector, LivePrometheusAdapter]] = None):
        super().__init__(
            name="query_db_metrics",
            description="Query database latency metrics and query execution histograms"
        )
        if metrics_collector is not None:
            self._collector = metrics_collector
        else:
            settings = get_settings()
            if settings.is_live_mode():
                self._collector = LivePrometheusAdapter()
            else:
                self._collector = None

    def set_collector(self, collector: Union[MetricsCollector, LivePrometheusAdapter]) -> None:
        self._collector = collector

    def execute(self, service: str, **kwargs) -> ToolResult:
        t0 = time.perf_counter()
        if not self._collector:
            return ToolResult(
                tool_name=self.name,
                status=ToolExecutionStatus.EVIDENCE_SOURCE_UNAVAILABLE,
                error_message="MetricsCollector not connected",
                duration_ms=(time.perf_counter() - t0) * 1000.0
            )

        try:
            stats = self._collector.calculate_service_health_stats(service)
            duration_ms = (time.perf_counter() - t0) * 1000.0
            if "error" in stats:
                return ToolResult(tool_name=self.name, status=ToolExecutionStatus.NO_EVIDENCE_FOUND,
                                  error_message=stats["error"], duration_ms=duration_ms)
            from observability.logs.collector import global_log_collector
            from agent.investigator.evidence_rules import classify_log_message
            from agent.hypothesis.models import HypothesisCategory
            is_live = getattr(self._collector, "is_live_telemetry", False) or isinstance(self._collector, LivePrometheusAdapter)
            # the in-process log buffer belongs to the simulator; live log sources are separate tools
            logs = [] if is_live else [l for l in global_log_collector.query_logs(service=service, start_ts=time.time() - 900, limit=1000)
                                       if l.level in ("WARN", "WARNING", "ERROR", "CRITICAL")]
            db_errors = [l for l in logs if HypothesisCategory.DATABASE in classify_log_message(l.message)]
            if not stats.get("db_query_count") and not db_errors:
                return ToolResult(tool_name=self.name, status=ToolExecutionStatus.NO_EVIDENCE_FOUND,
                                  error_message=f"no database instrumentation exposed by {service}", duration_ms=duration_ms)
            collector_name = "PrometheusLiveCollector" if is_live else "MetricsCollector"
            q = f"query_db_metrics(service={service})"
            evidence = []
            if stats.get("db_query_count"):
                mean = stats["db_query_mean_ms"]
                evidence.append(NormalizedEvidence.create(
                    source=EvidenceSource.DATABASE, evidence_type=EvidenceType.DATABASE_METRIC,
                    summary=f"DB mean query latency on {service}: {mean} ms over {int(stats.get('db_query_count', 0))} queries",
                    data={"service": service, "metric": "db_query_mean_ms", "value": mean,
                          "query_count": stats.get("db_query_count", 0)},
                    query=q, collector=collector_name, reliability=0.99))
            if not is_live:
                evidence.append(NormalizedEvidence.create(
                    source=EvidenceSource.LOGS, evidence_type=EvidenceType.LOG_RECORD,
                    summary=f"{len(db_errors)} database-error log lines on {service} in the last 15 min",
                    data={"service": service, "metric": "db_error_log_count", "value": len(db_errors),
                          "samples": [l.message[:160] for l in db_errors[:3]]},
                    query=q, collector="LogCollector", reliability=0.95))
            return ToolResult(tool_name=self.name, status=ToolExecutionStatus.SUCCESS, evidence=evidence,
                              raw_output={"db_query_mean_ms": stats.get("db_query_mean_ms"), "db_error_log_count": len(db_errors)},
                              duration_ms=duration_ms)
        except Exception as exc:
            return ToolResult(
                tool_name=self.name,
                status=ToolExecutionStatus.EVIDENCE_SOURCE_UNAVAILABLE,
                error_message=f"Database query metrics failed: {str(exc)}",
                duration_ms=(time.perf_counter() - t0) * 1000.0
            )
