# Live Prometheus HTTP Telemetry Client
import json
import os
import time
from functools import cached_property
from typing import Dict, Any, List, Optional
import httpx
from backend.config import get_settings

class PrometheusLiveClient:
    def __init__(
        self,
        base_url: Optional[str] = None,
        bearer_token: Optional[str] = None,
        api_key: Optional[str] = None,
        timeout_seconds: float = 5.0,
        use_global_credentials: bool = True,
        service_label: str = "service",
        status_label: str = "status",
        transport: Optional[httpx.BaseTransport] = None
    ):
        settings = get_settings()
        self.base_url = (base_url or settings.PROMETHEUS_URL).rstrip("/")
        # per-environment clients must never inherit the global token (cross-environment credential bleed)
        self.bearer_token = bearer_token or (settings.PROMETHEUS_BEARER_TOKEN if use_global_credentials else None)
        self.api_key = api_key or (settings.PROMETHEUS_API_KEY if use_global_credentials else None)
        self.service_label = service_label
        self.status_label = status_label
        self._transport = transport
        self.timeout_seconds = timeout_seconds
        
        # Build headers
        self._headers: Dict[str, str] = {
            "Accept": "application/json"
        }
        if self.bearer_token:
            self._headers["Authorization"] = f"Bearer {self.bearer_token}"
        if self.api_key:
            self._headers["X-API-Key"] = self.api_key

    @cached_property
    def _client(self) -> httpx.Client:
        """One kept-open connection: on Windows every new one to localhost first waits about 2 s for IPv6."""
        return httpx.Client(
            base_url=self.base_url,
            headers=self._headers,
            timeout=self.timeout_seconds,
            transport=self._transport
        )

    def check_health(self) -> bool:
        try:
            resp = self._client.get("/-/healthy")
            return resp.status_code == 200
        except Exception:
            return False

    def test(self) -> Dict[str, Any]:
        """A real query, so a wrong address or key fails here. Lists the programs whose web requests are measured."""
        res = self.query_instant(f"count by ({self.service_label}) (last_over_time(http_requests_total[1d]))")
        if res.get("status") != "success":
            return {"ok": False, "error": str(res.get("error", "not a Prometheus answer"))[:300]}
        return {"ok": True, "programs": self._names(res),
                "watched": self._names(self.query_instant(f"count by ({self.service_label}) (last_over_time(up[1d]))"))}

    def _names(self, res: Dict[str, Any]) -> List[str]:
        names = {r.get("metric", {}).get(self.service_label) for r in res.get("data", {}).get("result", [])}
        return sorted(n for n in names if n)

    def _number(self, query: str, time_ts: Optional[float] = None) -> Optional[float]:
        rows = self.query_instant(query, time_ts).get("data", {}).get("result", [])
        value = float(rows[0]["value"][1]) if rows else None
        return value if value == value else None  # NaN means no traffic, so nothing is known

    def stopped_programs(self) -> List[str]:
        return self._names(self.query_instant(f"max by ({self.service_label}) (up) == 0"))

    def program_state(self, program: str) -> Dict[str, Any]:
        """UNKNOWN when Prometheus does not watch it: no data is never proof that a program stopped."""
        sel = f"up{{{self.service_label}={json.dumps(program)}}}"
        share = self._number(f"avg({sel})")
        state = "UNKNOWN" if share is None else "HEALTHY" if share == 1 else "DEGRADED" if share > 0 else "DOWN"
        # shortcut: looks back 6 h; a program down for longer gets no start time and so cannot be blamed for new failures
        last_up = self._number(f"max(max_over_time(timestamp({sel} == 1)[6h:15s]))") if state == "DOWN" else None
        return {"status": state, "last_up": last_up}

    def failure_ratio(self, service: str, time_ts: Optional[float] = None) -> Optional[float]:
        """Share of requests answered 5xx in the 5 minutes before time_ts; None without traffic."""
        sel = f"{self.service_label}={json.dumps(service)}"
        return self._number(f'(sum(rate(http_requests_total{{{sel},{self.status_label}=~"5.."}}[5m])) or vector(0)) '
                            f"/ sum(rate(http_requests_total{{{sel}}}[5m]))", time_ts)

    def query_instant(self, query: str, time_ts: Optional[float] = None) -> Dict[str, Any]:
        params: Dict[str, Any] = {"query": query}
        if time_ts is not None:
            params["time"] = time_ts

        try:
            resp = self._client.get("/api/v1/query", params=params)
            resp.raise_for_status()
            return resp.json()
        except httpx.HTTPStatusError as exc:
            return {
                "status": "error",
                "errorType": "http_error",
                "error": f"HTTP {exc.response.status_code}: {exc.response.text}"
            }
        except httpx.RequestError as exc:
            return {
                "status": "error",
                "errorType": "connection_error",
                "error": f"Failed to connect to Prometheus at {self.base_url}: {str(exc)}"
            }
        except Exception as exc:
            return {
                "status": "error",
                "errorType": "unexpected_error",
                "error": str(exc)
            }

    def query_range(
        self,
        query: str,
        start_ts: float,
        end_ts: float,
        step_seconds: float = 15.0
    ) -> Dict[str, Any]:
        params = {
            "query": query,
            "start": start_ts,
            "end": end_ts,
            "step": f"{step_seconds}s"
        }
        try:
            resp = self._client.get("/api/v1/query_range", params=params)
            resp.raise_for_status()
            return resp.json()
        except httpx.HTTPStatusError as exc:
            return {
                "status": "error",
                "errorType": "http_error",
                "error": f"HTTP {exc.response.status_code}: {exc.response.text}"
            }
        except httpx.RequestError as exc:
            return {
                "status": "error",
                "errorType": "connection_error",
                "error": f"Failed to connect to Prometheus at {self.base_url}: {str(exc)}"
            }
        except Exception as exc:
            return {
                "status": "error",
                "errorType": "unexpected_error",
                "error": str(exc)
            }

    def query_service_metrics(self, service_name: str) -> Dict[str, float]:
        # Helper to query core service metrics from Prometheus
        L, S = self.service_label, self.status_label
        metrics_to_query = {
            "total_requests": f'sum(http_requests_total{{{L}="{service_name}"}})',
            "error_requests": f'sum(http_requests_total{{{L}="{service_name}",{S}=~"5.."}})',
            "error_rate": f'sum(rate(http_requests_total{{{L}="{service_name}",{S}=~"5.."}}[5m])) / sum(rate(http_requests_total{{{L}="{service_name}"}}[5m]))',
            "p95_latency_ms": f'histogram_quantile(0.95, sum(rate(http_request_duration_seconds_bucket{{{L}="{service_name}"}}[5m])) by (le)) * 1000',
            # CPU ms spent per request, from the standard client-library process counter
            "cpu_ms_per_request": f'sum(rate(process_cpu_seconds_total{{{L}="{service_name}"}}[5m])) / sum(rate(http_requests_total{{{L}="{service_name}"}}[5m])) * 1000',
            "db_query_mean_ms": f'sum(rate(db_query_duration_seconds_sum{{{L}="{service_name}"}}[5m])) / sum(rate(db_query_duration_seconds_count{{{L}="{service_name}"}}[5m])) * 1000',
            "db_query_count": f'sum(db_query_duration_seconds_count{{{L}="{service_name}"}})',
        }

        results: Dict[str, float] = {}
        errors = []
        for key, promql in metrics_to_query.items():
            res = self.query_instant(promql)
            if res.get("status") == "error":
                errors.append(res.get("error", "unknown"))
            if res.get("status") == "success":
                data_result = res.get("data", {}).get("result", [])
                if data_result and len(data_result) > 0:
                    val_tuple = data_result[0].get("value")
                    if val_tuple and len(val_tuple) == 2:
                        try:
                            val = float(val_tuple[1])
                            if not (val != val): # NaN check
                                results[key] = round(val, 4)
                        except (ValueError, TypeError):
                            pass  # non-numeric sample: leave the metric absent rather than invent a value
        if errors and len(errors) == len(metrics_to_query):
            # every query failed: the source is down, which is different from "no data"
            from tools.executor import ErrorClass, ToolError
            raise ToolError(ErrorClass.SOURCE_UNAVAILABLE, f"Prometheus unavailable: {errors[0]}")
        return results
