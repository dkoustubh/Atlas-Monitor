# ATS Atlas Top - AI Infrastructure Monitoring Platform

ATS Atlas Top is a production-ready, lightweight Network Operations Center (NOC) dashboard designed to monitor GPUs, workstation CPU/RAM usage, network health, and Ollama/LLM token metrics across office desks and user systems. It renders a beautiful character-based office floor map inside your terminal.

## Architecture

- **`server/`**: FastAPI central server, providing agent WebSocket channels, acting as the **Atlas Gateway** (Ollama proxy) to intercept completions and count tokens in real-time, storing statistics to Redis (live metrics) and PostgreSQL (historical metrics).
- **`agent/`**: A lightweight background daemon that runs on workstation PCs and pushes metrics via WebSocket.
- **`atlas_top/`**: The TUI terminal dashboard client built using `Textual` and `Rich`.
- **`configs/floor0.yaml`**: Configuration coordinate assignments representing physical desk placements on the office floor.

---

## Installation & Setup

### 1. Start Services (PostgreSQL & Redis)

Start the database and cache services using Docker Compose:

```bash
docker compose up -d
```

### 2. Configure Python Environment

Execute the automated installer to set up the virtual environment, install requirements, and create the shell runners:

```bash
./install.sh
```

---

## Running the Application

### 1. Launch Central Server

Start the FastAPI coordination server (runs on port `8000` by default):

```bash
./atlas-server
```

### 2. Launch Client Workstation Agent

Run the metrics reporter agent on a workstation (needs to be run on each machine mapped in the NOC):

```bash
./atlas-agent
```

### 3. Launch TUI Terminal Dashboard

Open the NOC monitoring interface:

```bash
./atlas-top
```

---

## Simulating Traffic (Demo Mode)

To experience the live NOC dashboard instantly without configuring multiple physical PCs or sending real Ollama requests:

1. Ensure the docker containers are running: `docker compose up -d`
2. Start the central server: `./atlas-server`
3. Launch the traffic simulation daemon:
   ```bash
   python3 scripts/simulate_traffic.py
   ```
4. Start the dashboard interface: `./atlas-top`

The dashboard will showcase live CPU, VRAM, and GPU progress bars, update model speeds (tokens/sec), log activity feeds, and draw historical sparklines!

---

## Keybindings

- **`↑ / ↓ / ← / →`** or **`W / S / A / D`**: Navigate focus between office desk cards.
- **`Enter`**: View detailed logs/breakdown for the focused user desk.
- **`A`**: Add a new desk card dynamically (prompts name and IP).
- **`R`**: Clear/Refresh stats.
- **`Q`**: Quit the application.
