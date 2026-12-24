# Root-cause report that keeps four kinds of statement apart: what was observed, what was inferred from it,
# which hypotheses remain, and what was assumed or could not be checked.
from typing import Any, Dict, List

from agent.playbooks.catalogue import global_playbook_catalogue

FIX_TEMPLATES = {
    "deployment": ("Roll back the release (or disable the new code path behind its flag), then fix forward.",
                   "Error rate returns to the pre-release baseline within minutes of the rollback.",
                   "Features shipped in the release disappear until the fix is redeployed.",
                   "Redeploy the reverted version once the defect is fixed and verified in staging."),
    "database": ("Find the slow or failing queries (index, lock or pool exhaustion) and fix that cause; restarting only clears leaked connections.",
                 "DB latency and DB error logs drop; request latency follows.",
                 "Index builds can lock tables; restarts drop in-flight requests.",
                 "Drop the new index / restore previous pool settings."),
    "dependency": ("Fail fast on the degraded dependency (circuit breaker, timeouts, fallback) and contact its owner.",
                   "Own error rate and latency stop tracking the dependency's health.",
                   "Requests needing the dependency get degraded responses.",
                   "Close the breaker once the dependency's probes are healthy."),
    "resource": ("Add capacity or restart saturated instances, then find what consumes CPU/memory/file handles.",
                 "CPU per request and p95 latency fall back to baseline.",
                 "Restarts drop in-flight work; scaling costs money.",
                 "Scale back down after the root consumer is fixed."),
    "queue": ("Scale consumers and remove poison messages (dead-letter), then check why consumers stalled.",
              "Queue depth drains and consumer lag falls.",
              "Faster draining can overload downstream systems.",
              "Return consumer count to normal once lag is zero."),
    "availability": ("Check the hosting dashboard (is the deployment or process running?), then DNS, the TLS certificate and the CDN; "
                     "redeploy or restart the last good version if the app crashed.",
                     "The health URL answers 2xx again within normal latency.",
                     "A redeploy briefly serves the old version; a restart drops in-flight requests.",
                     "Promote the previous deployment again if the redeploy does not recover it."),
}


def build_report(rec) -> Dict[str, Any]:
    st = rec.state
    d = rec.report.root_cause_decision if rec.report else None
    facts: List[Dict[str, Any]] = []
    for a in st.action_history:
        evs = [st.evidence_store[e] for e in a.evidence_ids if e in st.evidence_store]
        if a.error_class and a.error_class != "EMPTY_RESULT":
            facts.append({"tool": a.tool_name, "observation": f"tool failed: {a.error_class}", "evidence_ids": []})
            continue
        if not evs:
            facts.append({"tool": a.tool_name, "observation": "no data returned", "evidence_ids": []})
            continue
        sample = "; ".join(e.summary for e in evs[:3]) + (f" (+{len(evs) - 3} more)" if len(evs) > 3 else "")
        facts.append({"tool": a.tool_name, "observation": sample, "evidence_ids": [e.evidence_id for e in evs],
                      "hashes_verified": all(e.verify_integrity() for e in evs)})
    inferences = [{"step": a.step_index, "category": x["category"], "effect": x["effect"], "weight": x["weight"],
                   "because": x["rationale"], "evidence_id": x["evidence_id"]}
                  for a in st.action_history for x in a.assessments]
    hyps = [{"category": h.category.value, "service": h.target_service, "confidence": h.confidence, "status": h.status.value,
             "supporting": len(h.supporting_evidence), "contradicting": len(h.contradicting_evidence)}
            for h in st.hypothesis_set.get_ranked_hypotheses()]
    remediation = None
    if rec.proposal and d and not d.is_unknown:
        pb = global_playbook_catalogue.get_playbook(rec.proposal.action_type.value)
        fix, impact, side, rollback = FIX_TEMPLATES.get(d.root_cause_category.value, ("", "", "", ""))
        remediation = {
            "problem": d.description, "supporting_evidence": d.supporting_evidence_ids,
            "suggested_fix": fix, "catalogue_action": rec.proposal.action_type.value, "parameters": rec.proposal.parameters,
            "expected_impact": impact, "potential_side_effects": side, "risk": rec.proposal.risk_level.value,
            "rollback_strategy": (pb.reversal_procedure if pb else rollback) or rollback,
            "verification_criteria": "health probe passes and error logs in the verification window fall below 10% of the pre-remediation count",
            "executable_here": rec.approval_id is not None,
        }
    elif d and not d.is_unknown and d.root_cause_category.value in FIX_TEMPLATES:
        # no catalogue playbook fits (e.g. a site outage): still tell the human what to do; nothing is executable here
        fix, impact, side, rollback = FIX_TEMPLATES[d.root_cause_category.value]
        remediation = {
            "problem": d.description, "supporting_evidence": d.supporting_evidence_ids, "suggested_fix": fix,
            "catalogue_action": "none (manual)", "parameters": {}, "expected_impact": impact, "potential_side_effects": side,
            "risk": "decided by the operator", "rollback_strategy": rollback,
            "verification_criteria": "health probe passes and error logs in the verification window fall below 10% of the pre-remediation count",
            "executable_here": False,
        }
    seen = [e.data for e in st.evidence_store.values() if e.data.get("dependency_service")]
    stopped = next((x["dependency_service"] for x in seen if remediation and not d.is_unknown and x["dependency_service"] == d.root_cause_service
                    and x.get("data", {}).get("source") == "prometheus" and x["data"]["status"] == "DOWN"), None)
    if stopped:
        remediation["suggested_fix"] = f"Start {stopped} again, then check the website. If it stops again, look at what it wrote last."
        remediation["expected_impact"] = "Requests stop failing within a few minutes."
    down = {x["dependency_service"] for x in seen if x.get("clue") or (x.get("data", {}).get("source") == "prometheus" and x["data"]["status"] == "DOWN")}
    return {
        "stopped_program": stopped, "clues": [f"{name} is not running. It may be related." for name in sorted(down - {stopped})],
        "investigation_id": rec.investigation_id, "phase": rec.phase.value,
        "conclusion": None if not d else {
            "status": "UNDETERMINED" if d.is_unknown else "MOST_LIKELY_ROOT_CAUSE",
            "statement": d.description if d.is_unknown else
            f"Most likely root cause: {d.root_cause_category.value} on {d.root_cause_service} "
            f"(confidence score {d.confidence:.2f}; a score, not a probability)",
            "confidence": d.confidence},
        "observed_facts": facts,
        "inferences": inferences,
        "hypotheses": hyps,
        "assumptions_and_gaps": {"assumptions": rec.assumptions, "inferred_inputs": rec.inferences,
                                 "missing_information": rec.missing_information,
                                 "unresolved_questions": d.unresolved_questions if d else []},
        "timeline": [{"ts": p["ts"], "phase": p["to"], "reason": p["reason"]} for p in rec.phase_history],
        "recommended_remediation": remediation,
        "verification": rec.outcome if rec.phase.value in ("RESOLVED", "ROLLED_BACK") else None,
        "escalation_reason": rec.escalation_reason,
    }
