# Dynamic Evidence Action Selector / Utility Router with Historical Memory Integration
from typing import Dict, Any, List, Optional, Tuple
from agent.hypothesis.models import HypothesisSet, HypothesisStatus, HypothesisCategory
from tools.registry import ToolRegistry
from agent.memory.store import HistoricalMemoryStore, global_memory_store

class EvidenceSelector:
    def __init__(
        self,
        tool_registry: ToolRegistry,
        memory_store: Optional[HistoricalMemoryStore] = None,
        use_memory: bool = True
    ):
        self.tool_registry = tool_registry
        self.memory_store = memory_store or global_memory_store
        self.use_memory = use_memory

    @staticmethod
    def args_for(tool_name: str, target_service: str) -> Dict[str, Any]:
        if tool_name == "inspect_dependency_health":
            return {}
        if tool_name == "query_logs":
            return {"service": target_service, "limit": 300}
        if tool_name == "query_traces":
            return {"service": target_service}
        return {"service": target_service}

    def select_next_action(
        self,
        hypothesis_set: HypothesisSet,
        executed_actions: List[Tuple[str, str]], # (tool_name, service)
        target_service: str,
        symptom_text: str = ""
    ) -> Optional[Tuple[str, Dict[str, Any]]]:
        details = self.select_next_action_details(hypothesis_set, executed_actions, target_service, symptom_text)
        if not details:
            return None
        return (details[0], details[1])

    def select_next_action_details(
        self,
        hypothesis_set: HypothesisSet,
        executed_actions: List[Tuple[str, str]], # (tool_name, service)
        target_service: str,
        symptom_text: str = ""
    ) -> Optional[Tuple[str, Dict[str, Any], str, float]]: # tool_name, args, reason, cost
        # 1. Experience-Guided Strategy Prioritization if memory is enabled
        if self.use_memory and self.memory_store and symptom_text:
            recommended_tools = self.memory_store.get_recommended_actions(target_service, symptom_text)
            for tool_name in recommended_tools:
                args = {"service": target_service} if tool_name not in ["inspect_dependency_health"] else {}
                action_key = (tool_name, str(args.get("service", "")))
                tool_obj = self.tool_registry.get_tool(tool_name)
                if action_key not in executed_actions and tool_obj:
                    reason = f"Prior Experience Guidance: Historical incident on {target_service} matched symptom keywords; prioritized {tool_name} from successful prior resolution path"
                    return (tool_name, args, reason, tool_obj.cost_estimate)

        # 2. Information-gain ranking: a tool is worth what it can tell us about the hypotheses we are
        #    still unsure about (uncertainty peaks at 0.5), divided by what it costs to run.
        from agent.investigator.evidence_rules import TOOL_INFORMS
        active_hypotheses = hypothesis_set.get_active_hypotheses()
        if not active_hypotheses:
            return None
        executed_tools = {t for t, _ in executed_actions}
        best = None
        for tool_name, cats in TOOL_INFORMS.items():
            tool_obj = self.tool_registry.get_tool(tool_name)
            if tool_obj is None or tool_name in executed_tools:
                continue
            informed = [h for h in active_hypotheses if h.category in cats]
            if not informed:
                continue
            gain = sum(1.0 - abs(h.confidence - 0.5) * 2 for h in informed)
            score = gain / max(tool_obj.cost_estimate, 0.1)
            if best is None or score > best[0]:
                best = (score, tool_name, informed, tool_obj)
        if best is not None:
            score, tool_name, informed, tool_obj = best
            cats = ", ".join(f"{h.category.value}={h.confidence:.2f}" for h in informed)
            reason = f"Information gain {score:.2f}: informs {cats} at cost {tool_obj.cost_estimate}"
            return (tool_name, self.args_for(tool_name, target_service), reason, tool_obj.cost_estimate)

        # 3. Fallback General Diagnostics
        fallbacks = [
            ("compare_versions", {"service": target_service}, f"Diagnostic Diff: Compare active software version against baseline for {target_service}"),
            ("query_logs", {"service": target_service, "level": "ERROR"}, f"Log Analysis: Centralized structured error log search on {target_service}"),
            ("query_traces", {"service": target_service, "only_errors": True}, f"Distributed Tracing: Query failing span bottlenecks on {target_service}"),
            ("query_metrics", {"service": target_service}, f"Telemetry Sweep: Scrape Prometheus request and error rates on {target_service}"),
        ]
        for tool_name, args, reason in fallbacks:
            action_key = (tool_name, str(args.get("service", "")))
            tool_obj = self.tool_registry.get_tool(tool_name)
            if action_key not in executed_actions and tool_obj:
                return (tool_name, args, reason, tool_obj.cost_estimate)

        return None
