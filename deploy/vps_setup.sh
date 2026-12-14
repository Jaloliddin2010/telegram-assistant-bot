#!/usr/bin/env bash
set -euo pipefail

# Ubuntu / Debian Linux VPS (masalan, Oracle Cloud Always Free) uçun xavfsiz örnatiş skripti.
# Işlatiş: sudo bash deploy/vps_setup.sh

APP_DIR="${APP_DIR:-/opt/telegram-assistant-bot}"
SERVICE_NAME="telegram-assistant-bot.service"
SERVICE_USER="${SERVICE_USER:-ubuntu}"
SERVICE_GROUP="${SERVICE_GROUP:-${SERVICE_USER}}"

if [[ "$(id -u)" -ne 0 ]]; then
  echo "Xatolik: uşbu skriptni sudo / root huquqi bilan işga tuşiring."
  exit 1
fi

echo "[1/6] Vaqt zonasi Asia/Tashkent (UTC+5) ga sozlanmoqda..."
if command -v timedatectl >/dev/null 2>&1; then
  timedatectl set-timezone Asia/Tashkent || true
fi
ln -sf /usr/share/zoneinfo/Asia/Tashkent /etc/localtime
echo "Asia/Tashkent" > /etc/timezone

echo "[2/6] Tizim paketlari va SQLite/Python vositalari örnatilmoqda..."
export DEBIAN_FRONTEND=noninteractive
apt-get update -y
apt-get install -y --no-install-recommends \
  python3 \
  python3-venv \
  python3-pip \
  git \
  sqlite3 \
  tzdata

# Python 3.13 mavjud bölsa ustuvor işlatiladi, aks holda tizimdagi python3 olinadi.
if command -v python3.13 >/dev/null 2>&1; then
  PYTHON_BIN="$(command -v python3.13)"
else
  PYTHON_BIN="$(command -v python3)"
fi
echo "Tanlangan Python: ${PYTHON_BIN} ($("${PYTHON_BIN}" --version))"

echo "[3/6] Loyiha papkalari va ruxsatlar tekşirilmoqda: ${APP_DIR}"
mkdir -p "${APP_DIR}" "${APP_DIR}/data" "${APP_DIR}/data/backups"

SCRIPT_REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
if [[ "${SCRIPT_REPO_DIR}" != "${APP_DIR}" ]]; then
  cp -a "${SCRIPT_REPO_DIR}/." "${APP_DIR}/"
fi

echo "[4/6] Virtual muhit (.venv) va requirements.txt örnatilmoqda..."
"${PYTHON_BIN}" -m venv "${APP_DIR}/.venv"
"${APP_DIR}/.venv/bin/pip" install --upgrade pip
"${APP_DIR}/.venv/bin/pip" install -r "${APP_DIR}/requirements.txt"

echo "[5/6] .env va maʼlumotlar papkasi xavfsizligi tekşirilmoqda..."
if [[ ! -f "${APP_DIR}/.env" ]]; then
  cp "${APP_DIR}/.env.example" "${APP_DIR}/.env"
  chmod 600 "${APP_DIR}/.env"
  echo "Eslatma: ${APP_DIR}/.env yaratildi — unga haqiqiy kalitlar va DB_PATH qiymatini kiriting."
else
  chmod 600 "${APP_DIR}/.env"
  echo "Mavjud ${APP_DIR}/.env topildi (ruxsat 600 qilib tekşirildi)."
fi

chmod 700 "${APP_DIR}/data" "${APP_DIR}/data/backups"
if id -u "${SERVICE_USER}" >/dev/null 2>&1; then
  chown -R "${SERVICE_USER}:${SERVICE_GROUP}" "${APP_DIR}"
fi

echo "[6/6] systemd servis fayli örnatilmoqda..."
if [[ -f "${APP_DIR}/deploy/${SERVICE_NAME}" ]]; then
  cp "${APP_DIR}/deploy/${SERVICE_NAME}" "/etc/systemd/system/${SERVICE_NAME}"
  systemctl daemon-reload
fi

echo ""
echo "Örnatiş yakunlandi. Dublikat post çiqmasligi uçun servis avtomatik yoqilmadi."
echo "Keyingi qadamlar:"
echo "  1) ${APP_DIR}/.env faylini töldiring (chmod 600)."
echo "  2) Railwayʼdan /export_db orqali olingan .db faylni ${APP_DIR}/data/content_queue.db ga köçiring."
echo "  3) Avval Railway servisni töxtating."
echo "  4) Söng: sudo systemctl enable --now ${SERVICE_NAME}"
echo "  5) Loglar: sudo journalctl -u ${SERVICE_NAME} -f"
