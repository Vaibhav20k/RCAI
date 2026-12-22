# RCAI Centralized Topology Registry & Discovery Dispatcher
import time
from pathlib import Path
from typing import Set, Dict, Optional
from discovery.models import TopologyNode, DiscoveredTopology
from discovery.docker_adapter import DockerDiscoveryAdapter
from backend.config import get_settings

# Default static 5-service topology for zero-setup simulator and offline benchmark runs
DEFAULT_SIMULATOR_NODES: Dict[str, TopologyNode] = {
    "api-gateway": TopologyNode(
        service_id="api-gateway",
        name="API Gateway",
        service_type="gateway",
        ports=[8000],
        metrics_port=8000,
        has_metrics=True,
        is_db_related=False,
        depends_on=["order-service", "payment-service"]
    ),
    "order-service": TopologyNode(
        service_id="order-service",
        name="Order Service",
        service_type="service",
        ports=[8001],
        metrics_port=8001,
        has_metrics=True,
        is_db_related=False,
        depends_on=["payment-service", "worker-service", "database"]
    ),
    "payment-service": TopologyNode(
        service_id="payment-service",
        name="Payment Service",
        service_type="service",
        ports=[8002],
        metrics_port=8002,
        has_metrics=True,
        is_db_related=False,
        depends_on=["dependency-service", "database"]
    ),
    "dependency-service": TopologyNode(
        service_id="dependency-service",
        name="Partner Bank API",
        service_type="dependency",
        ports=[8003],
        metrics_port=8003,
        has_metrics=True,
        is_db_related=False,
        depends_on=[]
    ),
    "worker-service": TopologyNode(
        service_id="worker-service",
        name="Worker Queue",
        service_type="worker",
        ports=[8004],
        metrics_port=8004,
        has_metrics=True,
        is_db_related=False,
        depends_on=["queue"]
    ),
    "database": TopologyNode(
        service_id="database",
        name="Postgres DB",
        service_type="database",
        ports=[5432],
        metrics_port=None,
        has_metrics=False,
        is_db_related=True,
        depends_on=[]
    ),
    "queue": TopologyNode(
        service_id="queue",
        name="Redis Stream",
        service_type="infrastructure",
        ports=[6379],
        metrics_port=None,
        has_metrics=False,
        is_db_related=True,
        depends_on=[]
    )
}

_active_topology: Optional[DiscoveredTopology] = None

def get_default_simulator_topology() -> DiscoveredTopology:
    """Constructs the standard default simulator topology."""
    return DiscoveredTopology(
        nodes=dict(DEFAULT_SIMULATOR_NODES),
        discovery_mode="simulator",
        discovered_at=time.time()
    )

def load_compose_topology(compose_path: Path) -> DiscoveredTopology:
    """
    Parses a Compose YAML manifest and builds a DiscoveredTopology.
    Enables drop-in connection to any external project with a docker-compose.yml.
    Probes real HTTP sockets on mapped ports to determine LIVE vs SIMULATED vs UNREACHABLE.
    """
    from scripts.inspect_compose import analyze_compose
    from observability.live_http.collector import global_live_http_collector
    settings = get_settings()

    analysis = analyze_compose(compose_path)
    nodes = {}
    for detail in analysis.get("service_details", []):
        sid = detail["service"]
        svc_type = "database" if detail["is_db_related"] else ("gateway" if any(k in sid for k in ["front", "web", "ui"]) else "service")
        ports = detail.get("ports", [])
        
        # Probe candidate ports over real HTTP
        probe = global_live_http_collector.probe_service_liveness(sid, ports)
        if probe.is_live:
            node_mode = "LIVE"
            has_metrics = probe.has_metrics or detail.get("has_metrics", False)
            metrics_port = probe.metrics_port or (ports[0] if ports else None)
            status = "HEALTHY"
        else:
            if settings.DATA_SOURCE == "live":
                node_mode = "UNREACHABLE"
                status = "UNREACHABLE"
                has_metrics = False
                metrics_port = None
            else:
                node_mode = "SIMULATED"
                status = "HEALTHY"
                has_metrics = detail.get("has_metrics", False)
                metrics_port = ports[0] if ports else None

        nodes[sid] = TopologyNode(
            service_id=sid,
            name=sid.replace("-", " ").title(),
            service_type=svc_type,
            ports=ports,
            metrics_port=metrics_port,
            metrics_path="/metrics",
            has_metrics=has_metrics,
            is_db_related=detail.get("is_db_related", False),
            depends_on=[],
            mode=node_mode,
            status=status
        )
    topo = DiscoveredTopology(
        nodes=nodes,
        discovery_mode="compose",
        discovered_at=time.time()
    )
    set_active_topology(topo)
    return topo

def get_current_topology() -> DiscoveredTopology:
    """
    Returns the active system topology according to the configured RCAI_DISCOVERY_MODE.
    - 'compose' / RCAI_COMPOSE_FILE: Parses the target Compose manifest.
    - 'docker': Dynamically queries Docker daemon if no cached topology exists. Raises explicit error if unavailable.
    - 'none' (default): Returns the simulator / baseline 5-service topology.
    """
    global _active_topology
    if _active_topology is not None:
        return _active_topology

    settings = get_settings()
    if settings.RCAI_COMPOSE_FILE and Path(settings.RCAI_COMPOSE_FILE).is_file():
        return load_compose_topology(Path(settings.RCAI_COMPOSE_FILE))

    if settings.RCAI_DISCOVERY_MODE == "docker":
        adapter = DockerDiscoveryAdapter()
        try:
            discovered = adapter.discover()
            if discovered.nodes:
                _active_topology = discovered
                return _active_topology
            else:
                raise RuntimeError("Docker daemon active but no containers matching project were found.")
        except Exception as exc:
            raise RuntimeError(f"RCAI_DISCOVERY_MODE is set to 'docker' but Docker discovery failed: {exc}")

    return get_default_simulator_topology()

import contextvars

# Set by the orchestrator while it works on a registered real environment, so policy and playbook checks
# validate targets against that environment's services instead of the simulator topology.
topology_override: contextvars.ContextVar = contextvars.ContextVar("rcai_topology_override", default=None)
db_services_override: contextvars.ContextVar = contextvars.ContextVar("rcai_db_services_override", default=None)
# services RCAI can probe over HTTP from outside; empty for the simulator, so it never raises availability hypotheses
edge_services_override: contextvars.ContextVar = contextvars.ContextVar("rcai_edge_services_override", default=None)


def is_service_edge_probed(service_name: str) -> bool:
    return bool(service_name) and service_name in (edge_services_override.get() or set())


def get_current_topology_services() -> Set[str]:
    """
    Returns the set of recognized service identifiers from the current topology.
    Acts as the single source of truth for Policy Gate validation and Alert Ingestion.
    """
    ov = topology_override.get()
    if ov is not None:
        return set(ov)
    return get_current_topology().get_service_names()

def set_active_topology(topology: DiscoveredTopology) -> None:
    """Overrides the active topology (used in tests and dynamic discovery refresh)."""
    global _active_topology
    _active_topology = topology

def reset_active_topology() -> None:
    """Resets the cached active topology to default."""
    global _active_topology
    _active_topology = None

def is_service_db_related(service_name: str) -> bool:
    """
    Determines whether a service has database or datastore capabilities/dependencies
    in the active topology. Used to gate optimize_db_index playbook proposal.
    """
    if not service_name:
        return False
    dbo = db_services_override.get()
    if dbo is not None:
        return service_name in dbo
    topo = get_current_topology()
    node = topo.get_node(service_name)
    if node:
        if node.is_db_related:
            return True
        if any("database" in dep or "db" in dep for dep in node.depends_on):
            return True

    # Simulator defaults: order-service and payment-service interact directly with PostgreSQL
    if service_name in ["database", "postgres", "order-service", "payment-service"]:
        return True

    return False

def is_service_queue_related(service_name: str) -> bool:
    """
    Determines whether a service is asynchronous worker or message queue related
    in the active topology. Used for queue backlog hypothesis seeding.
    """
    if not service_name:
        return False
    topo = get_current_topology()
    node = topo.get_node(service_name)
    if node:
        if node.service_type == "worker":
            return True
        if any("queue" in dep or "stream" in dep for dep in node.depends_on):
            return True

    # Simulator defaults: worker-service and order-service interact with Redis stream
    if service_name in ["worker-service", "queue", "order-service"]:
        return True

    return False

