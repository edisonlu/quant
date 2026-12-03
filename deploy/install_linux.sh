#!/usr/bin/env bash
set -euo pipefail

# Quant Lab Linux deployment helper (Ubuntu 22.04/24.04 & Debian 12, x86_64 / aarch64)
# Usage:
#   bash deploy/install_linux.sh              # Install .venv + dependencies + .env
#   bash deploy/install_linux.sh --systemd    # Also install & enable systemd service

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
cd "${REPO_DIR}"

echo "=== Quant Lab Linux Setup ==="
ARCH="$(uname -m)"
OS_INFO="$(grep -E '^PRETTY_NAME=' /etc/os-release 2>/dev/null | cut -d= -f2- | tr -d '"' || uname -s)"
GLIBC_VER="$(ldd --version 2>/dev/null | head -n1 | awk '{print $NF}' || echo 'unknown')"
TOTAL_RAM_MB="$(awk '/MemTotal/ {printf "%d", $2/1024}' /proc/meminfo 2>/dev/null || echo 0)"
TOTAL_SWAP_MB="$(awk '/SwapTotal/ {printf "%d", $2/1024}' /proc/meminfo 2>/dev/null || echo 0)"

echo "Repo:   ${REPO_DIR}"
echo "OS:     ${OS_INFO}"
echo "Arch:   ${ARCH}"
echo "glibc:  ${GLIBC_VER}"
echo "RAM:    ${TOTAL_RAM_MB} MB (Swap: ${TOTAL_SWAP_MB} MB)"

if [ "${TOTAL_RAM_MB}" -gt 0 ] && [ "${TOTAL_RAM_MB}" -lt 1800 ] && [ "${TOTAL_SWAP_MB}" -lt 1024 ]; then
  echo ""
  echo "[WARN] Detected < 1.8 GB RAM and < 1 GB Swap. Running 6 pods + NautilusTrader may OOM."
  echo "       Recommended 2 GB Swap commands:"
  echo "         sudo fallocate -l 2G /swapfile && sudo chmod 600 /swapfile"
  echo "         sudo mkswap /swapfile && sudo swapon /swapfile"
  echo "         echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab"
fi

echo ""
echo "Checking OKX API connectivity..."
if curl -fsSL --max-time 5 "https://www.okx.com/api/v5/public/time" >/dev/null 2>&1; then
  echo "[OK] Direct connection to https://www.okx.com succeeded."
else
  echo "[WARN] Failed to reach https://www.okx.com directly within 5s."
  echo "       If this server is in Mainland China or geo-blocked, set OKX_PROXY_URL in .env."
fi

# Ensure uv is available
export PATH="${HOME}/.local/bin:${HOME}/.cargo/bin:${PATH}"
if ! command -v uv >/dev/null 2>&1; then
  echo ""
  echo "Installing uv..."
  curl -LsSf https://astral.sh/uv/install.sh | sh
  export PATH="${HOME}/.local/bin:${HOME}/.cargo/bin:${PATH}"
fi

echo ""
echo "Creating Python 3.12 virtualenv (.venv) and installing dependencies..."
uv venv --python 3.12 .venv
uv pip install --python .venv nautilus_trader pandas requests fastapi uvicorn

echo ""
echo "Verifying nautilus_trader import..."
.venv/bin/python -c "import nautilus_trader, fastapi, pandas; print('nautilus_trader:', nautilus_trader.__version__)"

if [ ! -f ".env" ]; then
  cp .env.example .env
  sed -i 's/^QUANT_LAB_RELOAD=.*/QUANT_LAB_RELOAD=0/' .env || true
  chmod 600 .env
  echo "[CREATED] .env from .env.example (mode 600)."
else
  chmod 600 .env || true
  echo "[OK] Existing .env preserved."
fi

if ! grep -qE '^QUANT_LAB_AUTH_PASS=.+' .env; then
  echo "[ACTION REQUIRED] QUANT_LAB_AUTH_PASS is empty in .env!"
  echo "                  Set a strong password before exposing the workbench to the internet."
fi

mkdir -p logs state data output

if [ "${1:-}" = "--systemd" ]; then
  SERVICE_USER="${SUDO_USER:-$(id -un)}"
  TMP_UNIT="$(mktemp)"
  sed -e "s|__USER__|${SERVICE_USER}|g" \
      -e "s|__REPO_DIR__|${REPO_DIR}|g" \
      "${SCRIPT_DIR}/quant-lab.service.example" > "${TMP_UNIT}"
  sudo cp "${TMP_UNIT}" /etc/systemd/system/quant-lab.service
  rm -f "${TMP_UNIT}"
  sudo systemctl daemon-reload
  sudo systemctl enable --now quant-lab
  sudo systemctl status quant-lab --no-pager || true
else
  echo ""
  echo "Next steps:"
  echo "  1. Edit .env and set QUANT_LAB_AUTH_PASS + OKX_DEMO_* keys (or set OKX keys later in the web UI)."
  echo "  2. Install systemd service:"
  echo "       bash deploy/install_linux.sh --systemd"
  echo "     Or run manually:"
  echo "       QUANT_LAB_RELOAD=0 .venv/bin/python app.py"
fi
