# System architecture

```mermaid
flowchart LR
    subgraph Clients
        UI[Console - frontend/]
        CLI[scripts/run_eval.py]
        AM[Alertmanager webhook]
    end
    subgraph API["FastAPI - backend/api"]
        V1[/api/v1 router/]
        LEG[legacy routes]
        AUTH[API key + correlation id middleware]
    end
    subgraph Runtime["agent/runtime"]
        SVC[InvestigationService<br/>phase machine, leases, approvals]
        STORE[(SQLite store<br/>investigations, events chain,<br/>tool_executions, approvals, eval runs)]
    end
    subgraph Agent
        GEN[HypothesisGenerator<br/>LLM optional]
        LOOP[ActiveInvestigator<br/>info-gain selection]
        RULES[evidence_rules]
        VER[RootCauseVerifier]
        PB[PlaybookSelector + catalogue]
        POL[PolicyEngine]
    end
    subgraph Tools
        EXE[ToolExecutor<br/>auth, timeout, retry, breaker]
        T1[metrics / db / logs / traces / deploys / health]
        REM[remediation executors<br/>simulated, docker, k8s, webhook]
    end
    subgraph Env["Environment"]
        SIM[In-process simulator<br/>5 services + fault injector]
        LIVE[Prometheus / live HTTP]
    end
    UI --> AUTH --> V1 & LEG
    AM --> LEG
    CLI --> EVAL[benchmark/eval runner]
    V1 & LEG --> SVC
    EVAL --> SVC
    SVC <--> STORE
    SVC --> GEN & LOOP & VER & PB & POL
    LOOP --> RULES
    LOOP --> EXE --> T1 --> SIM & LIVE
    SVC --> REM --> SIM & LIVE
    POL -. verifies approval .-> STORE
```

## Request -> diagnosis -> remediation (sequence)
```mermaid
sequenceDiagram
    participant U as Operator UI
    participant A as API
    participant S as InvestigationService (worker)
    participant DB as Store
    participant T as Tools
    U->>A: POST /api/v1/investigations
    A->>DB: create (idempotency key), event INVESTIGATION_CREATED
    A-->>U: 202 investigation_id
    A->>S: submit (background)
    U->>A: GET /stream (SSE)
    loop each step
        S->>T: execute via ToolExecutor
        S->>DB: save state (version+1) + events, atomically
        A-->>U: relayed events
    end
    S->>DB: DIAGNOSIS, REMEDIATION_PROPOSED, APPROVAL_REQUESTED
    U->>A: POST /approval {approval_id, action_hash}
    A->>DB: PENDING -> APPROVED
    S->>DB: APPROVED -> CONSUMED -> EXECUTED
    S->>T: remediation (policy re-checks approval)
    S->>T: verify from fresh telemetry
    S->>DB: RESOLVED or ROLLED_BACK
```

## Where things live
| Concern | Module |
|---|---|
| Phases, resume, approvals | `agent/runtime/orchestrator.py` |
| Persistence, hash chain | `agent/runtime/store.py`, `agent/runtime/canonical.py` |
| One investigation step | `agent/investigator/loop.py` |
| Evidence -> hypothesis rules | `agent/investigator/evidence_rules.py` |
| Tool selection | `agent/routing/selector.py` |
| Tool reliability | `tools/executor.py` |
| Policy / approvals check | `agent/policies/engine.py` |
| Evaluation | `benchmark/eval/` + `benchmark/datasets/rcai_eval_v3.json` |
| Logging + metrics | `backend/observability.py` |
| Wiring | `backend/runtime.py` |

## Tracing one incident
`request_id` (HTTP) -> `investigation_id` (all events, tool executions, approvals) -> `execution_id` per tool call ->
`evidence_id` + `hash` per evidence item. `GET /api/v1/investigations/{id}/events` returns the full ordered trail;
`/tool-executions` gives every attempt; logs carry the same ids. OpenTelemetry export is not implemented.
