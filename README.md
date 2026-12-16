# Market Takip (Çankırı Merkez)

Çankırı Merkez'deki marketlerin aktif ve gelecek atıştırmalık indirimlerini hızlı, modüler ve bot kurallarına saygılı şekilde takip eden Python + SQLite aracı.

## Kurulum ve Çalıştırma

```powershell
cd C:\Users\reco\.gemini\antigravity\scratch\market-takip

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
$env:GEMINI_API_KEY="AIza..."
.\.venv\Scripts\python.exe -m market_takip.run
```

## Kurallar (`config.yaml`)
- **Boykot:** Ülker ve tüm Yıldız Holding / pladis markaları elenir.
- **Hariç tutulanlar:** Torku, ucuz fason gofret/bisküviler (`Centro`, `Xroll`, `Peki`, `Karmen`, `Bruno`, `Gof Gof`, `Süsse` vb.) ve düz bisküvi/kraker/galeta/grissini ürünleri.
- **Özel şartlar:** `Money ile`, `10 TL ve üzeri`, `1+1`, `3 Al 2 Öde`, `2 Öde 1'i Money İade` koşulları efektif birim fiyat ve `TL/kg` bazında hesaplanır.

## Android A101 Uygulaması Doğrulaması

Öne çıkan fırsatları (`EXTREME`, `NORMAL`, `GELECEK`) telefondaki resmi A101 Android uygulaması üzerinden otomatik arayıp gerçek zamanlı fiyatlarla karşılaştırır:

- **Gereksinimler:** USB hata ayıklama açık ve bağlı Android cihaz (`16f6c281` veya hazır ilk cihaz) ve `C:\Users\reco\.gemini\antigravity\scratch\a101-android-demo\tools\platform-tools\adb.exe`.
- **Ayarlar (`config.yaml` → `a101_app`):** `enabled`, `backend`, `demo_path`, `serial`, `max_queries`, `max_items_per_query`, `max_scrolls`, `max_per_query`, `cache_hours`.
- **Hızlı mod (`backend: auto | u2 | adb`):** `.venv` içinde isteğe bağlı `pip install uiautomator2` kuruluysa uygulama açık tutularak sorgu başına ~2–5 sn hızında çalışır; kurulu değilse otomatik `adb` moduna düşer.
- **PC'siz Uzak Mod (Tailscale + GitHub Actions):** Telefon üzerindeki `a101_demo.server` (`:8765`) Tailscale üzerinden açıksa, `A101_REMOTE_URL` (`http://100.x.y.z:8765`) ve `A101_REMOTE_TOKEN` tanımlanarak hem yerel PC'den hem de `.github/workflows/scan.yml` içinden (`TS_OAUTH_CLIENT_ID`, `TS_OAUTH_SECRET`, Tailscale ACL `"tagOwners": {"tag:ci": ["autogroup:admin"]}` ile) USB olmadan doğrudan telefona bağlanılır.
- **Normal tarama içinde otomatik doğrulama:** `.\.venv\Scripts\python.exe -m market_takip.run` çalıştırıldığında telefon bağlıysa 4. dış doğrulayıcı olarak devreye girer (atlamak için `--no-a101-app` kullanın; cihaz bağlı değilse veya CI ortamındaysa otomatik atlanır).
- **Tek başına (isteğe bağlı) kontrol komutu:**
  ```powershell
  .\.venv\Scripts\python.exe -m market_takip.a101_check
  # veya sorgu sınırı ile:
  .\.venv\Scripts\python.exe -m market_takip.a101_check --max 10
  ```
  Çıktı `reports\a101_kontrol_<tarih>.md` dosyasına kaydedilir.
