#!/bin/bash
set -e

echo "=== ATS Atlas Top Installer ==="

# Check Python version
if ! command -v python3 &> /dev/null; then
    echo "Error: Python 3 is required but not installed."
    exit 1
fi

PYTHON_VERSION=$(python3 -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')
echo "Detected Python version: $PYTHON_VERSION"

# Setup virtual environment
echo "Creating virtual environment in .venv..."
python3 -m venv .venv
source .venv/bin/activate

echo "Upgrading pip..."
pip install --upgrade pip

echo "Installing required Python packages..."
pip install fastapi uvicorn websockets redis sqlalchemy asyncpg pyyaml psutil pynvml textual rich httpx aiosqlite

# Create atlas-top runner script
echo "Generating atlas-top runner script..."
cat << 'EOF' > atlas-top
#!/bin/bash
DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" && pwd )"
cd "$DIR"
export PYTHONPATH="."
# Load environment variables if .env exists
if [ -f ".env" ]; then
    export $(grep -v '^#' ".env" | xargs)
fi
exec "$DIR/.venv/bin/python3" "atlas_top/app.py"
EOF

chmod +x atlas-top

echo "Generating atlas-server runner script..."
cat << 'EOF' > atlas-server
#!/bin/bash
DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" && pwd )"
cd "$DIR"
source ".venv/bin/activate"
export PYTHONPATH="."
# Load environment variables if .env exists
if [ -f ".env" ]; then
    export $(grep -v '^#' ".env" | xargs)
fi
PORT=${ATLAS_SERVER_PORT:-8000}
uvicorn server.server:app --host 0.0.0.0 --port $PORT
EOF

chmod +x atlas-server

echo "Generating atlas-agent runner script..."
cat << 'EOF' > atlas-agent
#!/bin/bash
DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" && pwd )"
cd "$DIR"
source ".venv/bin/activate"
export PYTHONPATH="."
if [ -f ".env" ]; then
    export $(grep -v '^#' ".env" | xargs)
fi
python3 "agent/agent.py"
EOF

chmod +x atlas-agent

echo "=== Installation Completed ==="
echo "You can now start services using the generated runners:"
echo "  1. Start Database & Redis:    docker compose up -d"
echo "  2. Run Central Server:        ./atlas-server"
echo "  3. Run Workstation Agent:     ./atlas-agent"
echo "  4. Run TUI Dashboard:          ./atlas-top"
