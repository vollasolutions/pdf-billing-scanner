#!/usr/bin/env bash
# PDF Scanner — one-shot environment bootstrap
# Run this once after cloning/creating the project.
# Usage: bash scripts/setup.sh

set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
echo "=== PDF Scanner Setup ==="
echo "Project: $PROJECT_DIR"
echo ""

# -----------------------------------------------------------------------
# 1. System dependencies via Homebrew
# -----------------------------------------------------------------------
echo ">>> Installing system dependencies..."
brew install python@3.12 uv ollama

# -----------------------------------------------------------------------
# 2. Python project dependencies
# -----------------------------------------------------------------------
echo ""
echo ">>> Installing Python dependencies with uv..."
cd "$PROJECT_DIR"
uv sync

# -----------------------------------------------------------------------
# 3. Runtime directories
# -----------------------------------------------------------------------
echo ""
echo ">>> Creating runtime directories..."
mkdir -p ~/Documents/inbox ~/Documents/processed ~/Documents/holding
mkdir -p "$PROJECT_DIR/logs"
echo "  ~/Documents/inbox      (drop PDFs here)"
echo "  ~/Documents/processed  (successfully uploaded originals)"
echo "  ~/Documents/holding    (manual review queue)"

# -----------------------------------------------------------------------
# 4. Pull Ollama models
# -----------------------------------------------------------------------
echo ""
echo ">>> Starting Ollama server for model downloads..."
# Start Ollama in background if not already running
if ! pgrep -x ollama > /dev/null 2>&1; then
    ollama serve &
    OLLAMA_PID=$!
    sleep 3
    STARTED_OLLAMA=true
else
    echo "  (Ollama already running)"
    STARTED_OLLAMA=false
fi

echo ""
echo ">>> Pulling Qwen2.5-32B (~20GB download — this will take a while)..."
ollama pull qwen2.5:32b

echo ""
echo ">>> Pulling Llama 3.2 Vision 11B (~8GB download)..."
ollama pull llama3.2-vision:11b

if [ "${STARTED_OLLAMA:-false}" = "true" ]; then
    kill "$OLLAMA_PID" 2>/dev/null || true
fi

# -----------------------------------------------------------------------
# 5. launchd agent for Ollama
# -----------------------------------------------------------------------
echo ""
echo ">>> Registering Ollama as a login service..."
# Ollama's brew formula installs a launchd plist automatically
OLLAMA_PLIST="$HOME/Library/LaunchAgents/homebrew.mxcl.ollama.plist"
if [ -f "$OLLAMA_PLIST" ]; then
    launchctl load "$OLLAMA_PLIST" 2>/dev/null || true
    echo "  Ollama launchd agent loaded"
else
    echo "  NOTE: Ollama launchd plist not found at expected path."
    echo "  Start Ollama manually before running the pipeline: ollama serve"
fi

# -----------------------------------------------------------------------
# Done — print next steps
# -----------------------------------------------------------------------
echo ""
echo "========================================================"
echo "  Setup complete! Next steps:"
echo "========================================================"
echo ""
echo "  1. Get Google Drive credentials (see SETUP.md for details):"
echo "     - Create a GCP project & enable the Drive API"
echo "     - Download OAuth credentials.json → save to:"
echo "       $PROJECT_DIR/credentials.json"
echo ""
echo "  2. Run the one-time OAuth flow:"
echo "     cd $PROJECT_DIR"
echo "     uv run python scripts/auth_gdrive.py"
echo ""
echo "  3. Load the pipeline as a background service:"
echo "     launchctl load ~/Library/LaunchAgents/com.willh.pdf-scanner.plist"
echo ""
echo "  4. Test it — drop a PDF into ~/Documents/inbox/"
echo "     then watch the log:"
echo "     tail -f $PROJECT_DIR/logs/pipeline.log"
echo ""
