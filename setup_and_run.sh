#!/usr/bin/env bash
# ╔══════════════════════════════════════════════════════════════╗
# ║  HYDRA Trading Bot — Setup & Launch Script                   ║
# ╚══════════════════════════════════════════════════════════════╝

set -e

BOLD='\033[1m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
RED='\033[0;31m'
CYAN='\033[0;36m'
NC='\033[0m'

echo -e "${CYAN}"
echo "╔══════════════════════════════════════════════════════════════╗"
echo "║                                                              ║"
echo "║   ██╗  ██╗██╗   ██╗██████╗ ██████╗  █████╗                  ║"
echo "║   ██║  ██║╚██╗ ██╔╝██╔══██╗██╔══██╗██╔══██╗                 ║"
echo "║   ███████║ ╚████╔╝ ██║  ██║██████╔╝███████║                 ║"
echo "║   ██╔══██║  ╚██╔╝  ██║  ██║██╔══██╗██╔══██║                 ║"
echo "║   ██║  ██║   ██║   ██████╔╝██║  ██║██║  ██║                 ║"
echo "║   ╚═╝  ╚═╝   ╚═╝   ╚═════╝ ╚═╝  ╚═╝╚═╝  ╚═╝                 ║"
echo "║                                                              ║"
echo "║   Multi-Market Autonomous Trading System v1.0                ║"
echo "║   with Anti-AI Edge & Timezone Arbitrage                     ║"
echo "║                                                              ║"
echo "╚══════════════════════════════════════════════════════════════╝"
echo -e "${NC}"

# ── Check Python ──
echo -e "${BOLD}[1/5] Checking Python...${NC}"
if command -v python3 &> /dev/null; then
    PYTHON=python3
    PY_VERSION=$(python3 --version 2>&1)
    echo -e "  ${GREEN}✓ Found $PY_VERSION${NC}"
else
    echo -e "  ${RED}✗ Python 3 not found. Please install Python 3.10+${NC}"
    exit 1
fi

# ── Setup Virtual Environment ──
echo -e "\n${BOLD}[2/5] Setting up virtual environment...${NC}"
if [ ! -d "venv" ]; then
    $PYTHON -m venv venv
    echo -e "  ${GREEN}✓ Virtual environment created${NC}"
else
    echo -e "  ${GREEN}✓ Virtual environment already exists${NC}"
fi

source venv/bin/activate

# ── Install Dependencies ──
echo -e "\n${BOLD}[3/5] Installing dependencies...${NC}"
pip install --upgrade pip -q
pip install -r requirements.txt -q
echo -e "  ${GREEN}✓ All dependencies installed${NC}"

# ── Check .env ──
echo -e "\n${BOLD}[4/5] Checking configuration...${NC}"
if [ ! -f ".env" ]; then
    cp .env.template .env
    echo -e "  ${YELLOW}⚠ Created .env from template${NC}"
    echo -e "  ${YELLOW}  Please edit .env with your API keys before running!${NC}"
    echo ""
    echo -e "  ${BOLD}Required keys:${NC}"
    echo -e "    • DEGIRO_USERNAME / DEGIRO_PASSWORD"
    echo -e "    • NEWSAPI_KEY (free at newsapi.org)"
    echo -e "    • FINNHUB_KEY (free at finnhub.io)"
    echo -e "    • ANTHROPIC_API_KEY (for LLM sentiment analysis)"
    echo ""
    echo -e "  ${BOLD}Optional but recommended:${NC}"
    echo -e "    • REDDIT_CLIENT_ID / REDDIT_SECRET"
    echo -e "    • TWITTER_BEARER"
    echo ""
else
    echo -e "  ${GREEN}✓ .env file found${NC}"
fi

# ── Ready to Launch ──
echo -e "\n${BOLD}[5/5] Ready to launch!${NC}"
echo ""
echo -e "${BOLD}Usage:${NC}"
echo -e "  ${CYAN}python -m core.orchestrator${NC}          # Paper trading (safe mode)"
echo -e "  ${CYAN}python -m core.orchestrator --live${NC}    # LIVE trading (real money!)"
echo ""
echo -e "${YELLOW}⚠  IMPORTANT: The bot starts in PAPER TRADING mode by default.${NC}"
echo -e "${YELLOW}   Test thoroughly before switching to live mode.${NC}"
echo ""

# ── Parse args ──
if [ "$1" == "--run" ]; then
    echo -e "${GREEN}Starting Hydra in PAPER mode...${NC}"
    python -m core.orchestrator
elif [ "$1" == "--live" ]; then
    echo -e "${RED}Starting Hydra in LIVE mode...${NC}"
    python -m core.orchestrator --live
else
    echo -e "Add ${CYAN}--run${NC} to start in paper mode or ${RED}--live${NC} for live trading."
fi
