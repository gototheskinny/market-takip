#!/data/data/com.termux/files/usr/bin/bash
set -euo pipefail

REPO_URL="${1:-https://github.com/gototheskinny/market-takip.git}"
REPO_DIR="$HOME/market-takip"
ENV_FILE="$HOME/.market_takip_env"

echo "[1/5] Termux paketleri güncelleniyor (python, git, cronie)..."
pkg update -y
pkg install -y python git cronie

echo "[2/5] Repo indiriliyor / güncelleniyor: $REPO_DIR"
if [ -d "$REPO_DIR/.git" ]; then
  git -C "$REPO_DIR" pull --ff-only
else
  git clone --depth 1 "$REPO_URL" "$REPO_DIR"
fi

echo "[3/5] Hafif Python bağımlılıkları kuruluyor..."
pip install --upgrade pip
pip install --upgrade httpx beautifulsoup4 pyyaml

if [ ! -f "$ENV_FILE" ]; then
  echo ""
  echo "GitHub Fine-grained PAT gerekir (sadece market-takip reposunda Contents: Read and write)."
  printf "GITHUB_TOKEN (yazarken görünmez): "
  read -rs GH_TOK
  echo ""
  if [ -z "${GH_TOK:-}" ]; then
    echo "HATA: Token boş olamaz."
    exit 1
  fi
  umask 077
  printf 'GITHUB_TOKEN=%s
GITHUB_REPO=gototheskinny/market-takip
' "$GH_TOK" > "$ENV_FILE"
  chmod 600 "$ENV_FILE"
  unset GH_TOK
fi

echo "[4/5] İlk Yunus Online TR senkronizasyonu deneniyor..."
python "$REPO_DIR/scripts/sync_yunus.py" --push

echo "[5/5] Günlük 08:15 ve 17:15 zamanlanmış eşitleme kuruluyor..."
CRON_LINE="15 8,17 * * * cd "$REPO_DIR" && python scripts/sync_yunus.py --push >> "$HOME/yunus_sync.log" 2>&1"
EXISTING_CRON=$(crontab -l 2>/dev/null || true)
FILTERED_CRON=$(printf '%s
' "$EXISTING_CRON" | grep -v "scripts/sync_yunus.py" || true)
{
  [ -n "$FILTERED_CRON" ] && printf '%s
' "$FILTERED_CRON"
  printf '%s
' "$CRON_LINE"
} | crontab -

mkdir -p "$HOME/.termux/boot"
cat > "$HOME/.termux/boot/start-yunus-cron.sh" <<'EOF'
#!/data/data/com.termux/files/usr/bin/bash
termux-wake-lock || true
crond || true
EOF
chmod +x "$HOME/.termux/boot/start-yunus-cron.sh"

pgrep -x crond >/dev/null || crond
echo "Kurulum tamamlandı! Log dosyası: $HOME/yunus_sync.log"
