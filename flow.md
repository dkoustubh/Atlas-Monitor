# ATS ATLAS GPU Monitor Architecture & Flow Diagram

This document details the **Technology Stack** and **System Flow** of the ATS ATLAS GPU Monitor system. It explains how the transparent port interception gateway, active user telemetry tracking, and character-based Terminal NOC dashboard interact.

---

## 🛠️ Technology Stack

The system is built on a modular, high-performance asynchronous Python architecture:

```
┌────────────────────────────────────────────────────────┐
│               ATS ATLAS TUI DASHBOARD                  │
│       (Built with Textual, Rich & WebSockets)          │
└───────────────────────────▲────────────────────────────┘
                            │ (Telemetry frames via /ws/ui)
┌───────────────────────────┴────────────────────────────┐
│              FASTAPI CENTRAL NOC SERVER                │
│       (FastAPI, Uvicorn, AsyncIO Async Workers)        │
└─────────────▲─────────────────────────────▲────────────┘
              │ (Telemetry via /ws/agent)    │ (AI requests via Port 11434)
┌─────────────┴─────────────┐ ┌─────────────┴────────────┐
│    WORKSTATION AGENTS     │ │   COLLEAGUE AI CLIENTS   │
│   (psutil, WebSockets)    │ │   (Open WebUI, Curl...)  │
└───────────────────────────┘ └──────────────────────────┘
```

1. **Central NOC Server**:
   - **FastAPI**: Provides high-performance, asynchronous endpoints for telemetry reception, WebSocket broadcasting, and Ollama proxying.
   - **Uvicorn**: Lightweight ASGI web server.
   - **Httpx (AsyncClient)**: Handles non-blocking downstream requests and connection-pooling to the Ollama backend.

2. **Data Stores & Caching**:
   - **Redis**: Serves as the single source of truth for **live real-time stats** (active models, green desk cards, alert logs, and activity feeds). Includes a local in-memory `MockRedisClient` fallback.
   - **PostgreSQL**: Stores persistent historical records (database table `gateway_requests` and `token_usage`). Uses **SQLAlchemy Async Session** (`asyncpg`) and automatically falls back to **SQLite** (`atlas.db`) if Postgres is unavailable.

3. **Client Workstation Daemon (Agent)**:
   - **psutil**: Gathers system CPU, RAM, and network upload/download bandwidth metrics.
   - **websockets**: Keeps a low-latency, self-healing WebSocket pipe alive to the server.

4. **Terminal UI NOC Client (`atlas-top`)**:
   - **Textual**: A powerful rapid-rendering async terminal application framework.
   - **Rich**: Renders rich tables, progress bars, panels, colored layouts, and character-based live elements.

---

## 🔄 End-to-End Data & Request Flow

The project coordinates two core asynchronous pipelines: **Transparent AI Request Interception** and **Real-Time Telemetry NOC Broadcasting**.

---

### 1. Transparent AI Request Interception Flow

This pipeline intercepts, parses, logs, and proxies all incoming LLM completions transparently without changing client configurations.

```mermaid
sequenceDiagram
    autonumber
    actor Colleague as Colleague Client<br/>(Open WebUI / Curl / CLI)
    participant Gateway as ATS Gateway / FastAPI<br/>(Port 11434)
    participant Redis as Redis Cache<br/>(Live States)
    participant DB as PostgreSQL / SQLite<br/>(Telemetry Logs)
    participant Ollama as Ollama Engine<br/>(Local Port 11435)

    Colleague->>Gateway: POST /api/chat or /api/generate (Port 11434)
    Note over Gateway: Extracts client IP & maps to User Name<br/>(e.g., 192.168.11.56 -> Awadhoot)
    
    Gateway->>Redis: set_active_session(IP, User, Model)
    Note over Redis: Instantly marks desk card green<br/>(Status: ACTIVE_OLLAMA)
    
    Gateway->>Ollama: Proxies request to http://127.0.0.1:11435
    
    alt Streaming Response (stream: true)
        Ollama-->>Gateway: Streams token chunks in real-time
        loop For Each Chunk
            Gateway-->>Colleague: Yields chunk immediately
            Note over Gateway: Parses chunk in background to extract<br/>prompt & completion token counters
        end
    else Non-Streaming Response (stream: false)
        Ollama->>Gateway: Returns full JSON response
        Gateway->>Colleague: Returns response payload
        Note over Gateway: Extracts token counts from payload
    end

    Gateway->>Redis: clear_active_session(IP)
    Note over Redis: Resets desk card back to standard ONLINE state
    
    Note over Gateway: Calculates total tokens & prompt/completion speed (tok/sec)
    
    par Save Telemetry Async
        Gateway->>Redis: update_token_stats() & add_activity_feed_entry()
        Gateway->>DB: Persists GatewayRequest & TokenUsage to DB
    end
```

---

### 2. Telemetry NOC Broadcasting Flow (WebSocket NOC)

This pipeline collects system resource parameters and broadcasts them to the terminal NOC dashboard every second.

```mermaid
graph TD
    %% Node Definitions
    Sub1[Colleague PC 1 Agent] -->|1s WebSocket Ticks| WS_A
    Sub2[Colleague PC 2 Agent] -->|1s WebSocket Ticks| WS_A
    GPU_S[GPU Server Telemetry Scheduler] -->|Local NVML & psutil| Redis
    
    subgraph FastAPI Central NOC Server
        WS_A[/ws/agent endpoint] -->|Store Live System Stats| Redis[Redis / MockRedis]
        Scheduler[Background Scheduler] -->|Query active thresholds| Alerts[Redis Active Alerts]
        DB[(PostgreSQL / SQLite)]
    end
    
    Redis -->|Consolidate Telemetry| NOC_Builder[NOC Frame Builder]
    Alerts -->|Merge alerts| NOC_Builder
    DB -->|Query historical tokens/sparkline| NOC_Builder
    
    NOC_Builder -->|JSON Telemetry Frame| WS_UI[/ws/ui endpoint]
    WS_UI -->|1s Frame Broadcast| TUI[atlas-top Terminal UI NOC]

    %% Design Aesthetics
    classDef highlight fill:#005f73,stroke:#0a9396,stroke-width:2px,color:#fff;
    classDef database fill:#9b2226,stroke:#ae2012,stroke-width:2px,color:#fff;
    classDef client fill:#001219,stroke:#005f73,stroke-width:2px,color:#fff;
    
    class WS_A,WS_UI highlight;
    class Redis,DB,Alerts database;
    class TUI,Sub1,Sub2 client;
```

#### Step-by-Step Telemetry Execution:
1. **Agent Collection**: Workstation agents (`agent.py`) read system parameters (CPU, RAM, bandwidth) using `psutil` every second and transmit them to the central server's `/ws/agent` WebSocket.
2. **Redis Update**: The server updates `device:live:{ip}` in Redis. If a device IP has an active session in `gateway:active_sessions`, the server strictly overrides its status to `ACTIVE_OLLAMA`, preventing clients from spoofing their status.
3. **GPU Metrics**: A central background scheduler task query local GPU metrics (`gpu_util`, `vram_util`, `temp`, `power`) via `pynvml` on the GPU workstation directly.
4. **Alert Triggering**: The scheduler evaluates live resource metrics against system thresholds (e.g. GPU/VRAM/CPU > 90%). If violated, it logs a warning/critical alert to Redis.
5. **Frame Consolidation**: Every second, a background worker consolidates:
   - Desk live telemetry and statuses from Redis.
   - Leaderboards (today, week, month) from Redis sorted sets.
   - Active system alerts.
   - Historical hourly token count values from PostgreSQL/SQLite to draw sparkline charts.
6. **Broadcasting**: The consolidated frame is JSON-serialized and broadcasted to all connected terminal UI instances (`atlas-top`) via `/ws/ui`.
7. **Rendering**: `atlas-top` parses the frame and redraws the characters, custom progress bars, and alert streams instantly.
