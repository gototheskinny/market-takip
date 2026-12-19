# Market Takip (Çankırı Merkez)

Çankırı Merkez'deki marketlerin aktif ve gelecek atıştırmalık indirimlerini hızlı, modüler ve bot kurallarına saygılı şekilde takip eden Python + SQLite aracı.

## Kurulum ve Çalıştırma

```powershell
cd market-takip

# Tam çalıştırma (HTTP + Playwright + varsa Gemini Vision)
.\.venv\Scripts\python.exe -m market_takip.run

# Çok hızlı HTTP modu (BİM + Tarım Kredi/Gelecek Broşürler + Yunus Online)
.\.venv\Scripts\python.exe -m market_takip.run --no-browser

# Sadece belirli modüller
.\.venv\Scripts\python.exe -m market_takip.run --markets bim,indirimcipanda,yunus,marketfiyati
```

## Gelecek Afişler için Gemini 4 Hydrogen Vision

Gelecek tarihli A101 / ŞOK / Tarım Kredi broşür afişlerini `gemini-4-hydrogen` ile otomatik okumak için API anahtarını ortam değişkeni olarak tanımlayın (her afiş SHA-256 ve URL ile SQLite önbelleğine alınır; aynı afiş tekrar okunmaz):

```powershell
$env:GEMINI_API_KEY="<GEMINI_API_KEY>"
.\.venv\Scripts\python.exe -m market_takip.run
```

## Kurallar (`config.yaml`)
- **Boykot:** Ülker ve tüm Yıldız Holding / pladis markaları elenir.
- **Hariç tutulanlar:** Torku, ucuz fason gofret/bisküviler (`Centro`, `Xroll`, `Peki`, `Karmen`, `Bruno`, `Gof Gof`, `Süsse` vb.) ve düz bisküvi/kraker/galeta/grissini ürünleri.
- **Özel şartlar:** `Money ile`, `10 TL ve üzeri`, `1+1`, `3 Al 2 Öde`, `2 Öde 1'i Money İade` koşulları efektif birim fiyat ve `TL/kg` bazında hesaplanır.

## Birleşik Android Worker (`phone_worker/`) — A101, Getir ve GetirBüyük

Tüm telefon otomasyonu **tek bir repo (`market-takip/phone_worker/`)** ve telefon üzerinde **tek bir karanlık-ekran HTTP sunucusu (`:8765`, `unified_server.py`)** altında birleştirilmiştir. Ekran kapalıyken (LCD arka aydınlatma `0`) Tailscale üzerinden gelen komutları alır, A101 → Getir → GetirBüyük taramasını gerçekleştirip ekranı tekrar kapatarak veriyi (kırpılmış `png_b64` banner'lar dahil) geri gönderir.

- **Ayarlar (`config.yaml` → `a101_app`, `getir_app`):** İkisi de `demo_path: "phone_worker"`, `serial: ""` (veya `A101_ADB_SERIAL` / `GETIR_ADB_SERIAL`), `max_queries: 40`, `remote_timeout_sec: 480` kullanır.
- **Mevcut 6 GitHub Secret yeterlidir (ek secret gerekmez!):**
  - `A101_REMOTE_URL`, `A101_REMOTE_TOKEN`: Birleşik `:8765` Tailscale worker bağlantısı (`getir_app` ayrı `GETIR_REMOTE_URL` / `GETIR_REMOTE_TOKEN` verilmezse otomatik olarak bunları kullanır).
  - `GEMINI_API_KEY`: Broşür afişleri ve uzaktan gelen `png_b64` Getir banner'ları için Gemini Vision anahtarı.
  - `TS_OAUTH_CLIENT_ID`, `TS_OAUTH_SECRET`: Tailscale OAuth istemcisi (`tag:ci`).
  - `NTFY_TOPIC`: Bildirim kanalı (isteğe bağlı `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`).
- **Uç noktalar (`unified_server.py`, Bearer auth):**
  - `GET /health` (`unified: true`, `apps: ["a101", "getir", "getirbuyuk"]`)
  - `POST /search` (ve `/a101/search`)
  - `POST /getir/search` (`service: "getir" | "getirbuyuk"`, `include_campaigns: true` ile `png_b64` banner'lar dahil)
  - `GET|POST /getir/campaigns`
- **Rootlu telefona güncelleme (USB ADB):** `worker.env`, `u2.apk` ve çalışan `tailscaled` oturumuna dokunmadan yalnızca Python kodlarını ve Magisk `service.sh`'i günceller:
  ```powershell
  .\.venv\Scripts\python.exe scripts\sync_phone_worker.py
  ```
- **Çalıştırma seçenekleri:**
  ```powershell
  .\.venv\Scripts\python.exe -m market_takip.run              # İki aşamalı tam tarama (A101 → Getir → GetirBüyük)
  .\.venv\Scripts\python.exe -m market_takip.run --a101-only  # Yalnızca A101
  .\.venv\Scripts\python.exe -m market_takip.run --getir-only # Yalnızca Getir + GetirBüyük
  .\.venv\Scripts\python.exe -m market_takip.a101_check --max 10
  .\.venv\Scripts\python.exe -m market_takip.getir_check --max 10
  ```

## Güvenli GitHub Dağıtımı

Token repo dışına (`~/.market-takip-github.dpapi`) **Windows DPAPI** ile şifrelenerek kaydedilebilir. Öncelik sırası: `GITHUB_TOKEN` ortam değişkeni → `.env` → şifreli DPAPI kaydı.

```powershell
# Tek seferlik şifreli token kaydı (token ekranda gösterilmez)
.\.venv\Scripts\python.exe scripts\deploy_github.py --save-token

# Sonraki tek komutluk dağıtım
.\.venv\Scripts\python.exe scripts\deploy_github.py

# Kayıtlı token'ı sil
.\.venv\Scripts\python.exe scripts\deploy_github.py --clear-token

# Yükleme öncesi dosya listesi ve gizlilik/gizli anahtar kontrolü
.\.venv\Scripts\python.exe scripts\deploy_github.py --dry-run
```
