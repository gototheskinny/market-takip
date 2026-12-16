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
