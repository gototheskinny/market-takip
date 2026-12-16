from __future__ import annotations

import json
import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Optional

from .models import ConditionType, MarketRunResult, Offer, OfferStatus


class MarketDB:
    def __init__(self, db_path: str | Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.db_path))
        self.conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        cur = self.conn.cursor()
        cur.executescript(
            """
            CREATE TABLE IF NOT EXISTS offers (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                market TEXT NOT NULL,
                source TEXT NOT NULL,
                product_name TEXT NOT NULL,
                brand TEXT NOT NULL,
                gram_or_ml REAL,
                unit_kind TEXT NOT NULL,
                regular_price REAL,
                checkout_price REAL NOT NULL,
                effective_unit_price REAL NOT NULL,
                tl_per_kg_or_l REAL,
                discount_pct_own REAL,
                condition_type TEXT NOT NULL,
                condition_text TEXT NOT NULL,
                min_qty INTEGER NOT NULL,
                status TEXT NOT NULL,
                valid_from TEXT,
                valid_to TEXT,
                url TEXT,
                poster_url TEXT,
                normalized_key TEXT NOT NULL,
                is_snack_baseline INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL,
                UNIQUE(market, normalized_key, status, condition_type)
            );

            CREATE TABLE IF NOT EXISTS price_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                obs_date TEXT NOT NULL,
                market TEXT NOT NULL,
                normalized_key TEXT NOT NULL,
                product_name TEXT NOT NULL,
                effective_unit_price REAL NOT NULL,
                tl_per_kg_or_l REAL,
                condition_type TEXT NOT NULL,
                UNIQUE(obs_date, market, normalized_key, condition_type)
            );

            CREATE TABLE IF NOT EXISTS processed_posters (
                poster_url TEXT PRIMARY KEY,
                sha256 TEXT NOT NULL,
                market TEXT NOT NULL,
                valid_from TEXT,
                valid_to TEXT,
                extracted_json TEXT NOT NULL,
                model TEXT NOT NULL,
                processed_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS market_runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                run_at TEXT NOT NULL,
                market TEXT NOT NULL,
                source TEXT NOT NULL,
                status TEXT NOT NULL,
                raw_count INTEGER NOT NULL,
                kept_count INTEGER NOT NULL,
                filtered_json TEXT NOT NULL,
                duration_sec REAL NOT NULL,
                note TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS processed_brochures (
                brochure_url TEXT PRIMARY KEY,
                market TEXT NOT NULL,
                date_text TEXT NOT NULL,
                valid_from TEXT,
                valid_to TEXT,
                poster_urls_json TEXT NOT NULL,
                scanned_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS searched_queries (
                market TEXT NOT NULL,
                query TEXT NOT NULL,
                found_count INTEGER NOT NULL,
                searched_at TEXT NOT NULL,
                PRIMARY KEY (market, query)
            );

            CREATE TABLE IF NOT EXISTS notified_deals (
                deal_key TEXT PRIMARY KEY,
                price REAL NOT NULL,
                notified_at TEXT NOT NULL
            );
            """
        )
        self.conn.commit()

    def clear_stale_offers(self, today: date) -> None:
        """Delete expired offers whose valid_to < today."""
        self.conn.execute(
            "DELETE FROM offers WHERE valid_to IS NOT NULL AND valid_to < ?",
            (today.isoformat(),),
        )
        self.conn.commit()

    def upsert_offers(self, offers: list[Offer], obs_date: Optional[date] = None) -> None:
        now_iso = datetime.now().isoformat(timespec="seconds")
        obs_str = (obs_date or datetime.now().date()).isoformat()
        cur = self.conn.cursor()
        for o in offers:
            vf = o.valid_from.isoformat() if o.valid_from else None
            vt = o.valid_to.isoformat() if o.valid_to else None
            cur.execute(
                """
                INSERT INTO offers (
                    market, source, product_name, brand, gram_or_ml, unit_kind,
                    regular_price, checkout_price, effective_unit_price, tl_per_kg_or_l,
                    discount_pct_own, condition_type, condition_text, min_qty,
                    status, valid_from, valid_to, url, poster_url, normalized_key,
                    is_snack_baseline, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(market, normalized_key, status, condition_type) DO UPDATE SET
                    source=excluded.source,
                    product_name=excluded.product_name,
                    brand=excluded.brand,
                    gram_or_ml=excluded.gram_or_ml,
                    unit_kind=excluded.unit_kind,
                    regular_price=excluded.regular_price,
                    checkout_price=excluded.checkout_price,
                    effective_unit_price=excluded.effective_unit_price,
                    tl_per_kg_or_l=excluded.tl_per_kg_or_l,
                    discount_pct_own=excluded.discount_pct_own,
                    condition_text=excluded.condition_text,
                    min_qty=excluded.min_qty,
                    valid_from=excluded.valid_from,
                    valid_to=excluded.valid_to,
                    url=excluded.url,
                    poster_url=excluded.poster_url,
                    is_snack_baseline=excluded.is_snack_baseline,
                    updated_at=excluded.updated_at
                """,
                (
                    o.market,
                    o.source,
                    o.product_name,
                    o.brand,
                    o.gram_or_ml,
                    o.unit_kind,
                    o.regular_price,
                    o.checkout_price,
                    o.effective_unit_price,
                    o.tl_per_kg_or_l,
                    o.discount_pct_own,
                    o.condition_type.value,
                    o.condition_text,
                    o.min_qty,
                    o.status.value,
                    vf,
                    vt,
                    o.url,
                    o.poster_url,
                    o.normalized_key,
                    1 if o.is_snack_baseline else 0,
                    now_iso,
                ),
            )
            if o.status != OfferStatus.UPCOMING:
                cur.execute(
                    """
                    INSERT INTO price_history (
                        obs_date, market, normalized_key, product_name,
                        effective_unit_price, tl_per_kg_or_l, condition_type
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(obs_date, market, normalized_key, condition_type) DO UPDATE SET
                        effective_unit_price=excluded.effective_unit_price,
                        tl_per_kg_or_l=excluded.tl_per_kg_or_l
                    """,
                    (
                        obs_str,
                        o.market,
                        o.normalized_key,
                        o.product_name,
                        o.effective_unit_price,
                        o.tl_per_kg_or_l,
                        o.condition_type.value,
                    ),
                )
        self.conn.commit()

    def load_all_offers(self, max_age_hours: int = 36) -> list[Offer]:
        cutoff = (datetime.now() - timedelta(hours=max_age_hours)).isoformat(timespec="seconds")
        rows = self.conn.execute("SELECT * FROM offers WHERE updated_at >= ?", (cutoff,)).fetchall()
        out: list[Offer] = []
        for r in rows:
            out.append(
                Offer(
                    market=r["market"],
                    source=r["source"],
                    product_name=r["product_name"],
                    brand=r["brand"],
                    gram_or_ml=r["gram_or_ml"],
                    unit_kind=r["unit_kind"],
                    regular_price=r["regular_price"],
                    checkout_price=r["checkout_price"],
                    effective_unit_price=r["effective_unit_price"],
                    tl_per_kg_or_l=r["tl_per_kg_or_l"],
                    discount_pct_own=r["discount_pct_own"],
                    condition_type=ConditionType(r["condition_type"]),
                    condition_text=r["condition_text"],
                    min_qty=r["min_qty"],
                    status=OfferStatus(r["status"]),
                    valid_from=date.fromisoformat(r["valid_from"]) if r["valid_from"] else None,
                    valid_to=date.fromisoformat(r["valid_to"]) if r["valid_to"] else None,
                    url=r["url"] or "",
                    poster_url=r["poster_url"] or "",
                    normalized_key=r["normalized_key"],
                    is_snack_baseline=bool(r["is_snack_baseline"]),
                )
            )
        return out

    def get_history_avg(self, market: str, normalized_key: str, exclude_date: Optional[date] = None) -> Optional[float]:
        ex = (exclude_date or datetime.now().date()).isoformat()
        row = self.conn.execute(
            """
            SELECT AVG(tl_per_kg_or_l) AS avg_kg
            FROM price_history
            WHERE market = ? AND normalized_key = ? AND obs_date < ? AND tl_per_kg_or_l IS NOT NULL
            """,
            (market, normalized_key, ex),
        ).fetchone()
        if row and row["avg_kg"] is not None:
            return round(float(row["avg_kg"]), 2)
        return None

    def get_cached_poster(self, poster_url: str, sha256: Optional[str] = None) -> Optional[list[dict]]:
        row = self.conn.execute(
            "SELECT extracted_json FROM processed_posters WHERE poster_url = ?",
            (poster_url,),
        ).fetchone()
        if not row and sha256:
            row = self.conn.execute(
                "SELECT extracted_json FROM processed_posters WHERE sha256 = ?",
                (sha256,),
            ).fetchone()
        if row:
            return json.loads(row["extracted_json"])
        return None

    def save_poster(
        self,
        poster_url: str,
        sha256: str,
        market: str,
        valid_from: Optional[date],
        valid_to: Optional[date],
        items: list[dict],
        model: str,
    ) -> None:
        self.conn.execute(
            """
            INSERT INTO processed_posters (
                poster_url, sha256, market, valid_from, valid_to, extracted_json, model, processed_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(poster_url) DO UPDATE SET
                sha256=excluded.sha256,
                extracted_json=excluded.extracted_json,
                processed_at=excluded.processed_at
            """,
            (
                poster_url,
                sha256,
                market,
                valid_from.isoformat() if valid_from else None,
                valid_to.isoformat() if valid_to else None,
                json.dumps(items, ensure_ascii=False),
                model,
                datetime.now().isoformat(timespec="seconds"),
            ),
        )
        self.conn.commit()

    def save_brochures(self, brochures: list[dict]) -> None:
        if not brochures:
            return
        now_iso = datetime.now().isoformat(timespec="seconds")
        cur = self.conn.cursor()
        for b in brochures:
            vf = b.get("valid_from")
            vt = b.get("valid_to")
            vf_s = vf.isoformat() if isinstance(vf, date) else (str(vf) if vf else None)
            vt_s = vt.isoformat() if isinstance(vt, date) else (str(vt) if vt else None)
            cur.execute(
                """
                INSERT INTO processed_brochures (
                    brochure_url, market, date_text, valid_from, valid_to, poster_urls_json, scanned_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(brochure_url) DO UPDATE SET
                    date_text=excluded.date_text,
                    valid_from=excluded.valid_from,
                    valid_to=excluded.valid_to,
                    poster_urls_json=excluded.poster_urls_json,
                    scanned_at=excluded.scanned_at
                """,
                (
                    b["brochure_url"],
                    b["market"],
                    b.get("date_text", ""),
                    vf_s,
                    vt_s,
                    json.dumps(b.get("poster_urls", []), ensure_ascii=False),
                    now_iso,
                ),
            )
        self.conn.commit()

    def load_cached_brochures(self, max_age_hours: int = 20) -> dict[str, dict]:
        cutoff = (datetime.now() - timedelta(hours=max_age_hours)).isoformat(timespec="seconds")
        rows = self.conn.execute(
            "SELECT * FROM processed_brochures WHERE scanned_at >= ?",
            (cutoff,),
        ).fetchall()
        out: dict[str, dict] = {}
        for r in rows:
            out[r["brochure_url"]] = {
                "market": r["market"],
                "date_text": r["date_text"] or "",
                "valid_from": date.fromisoformat(r["valid_from"]) if r["valid_from"] else None,
                "valid_to": date.fromisoformat(r["valid_to"]) if r["valid_to"] else None,
                "poster_urls": json.loads(r["poster_urls_json"] or "[]"),
            }
        return out

    def load_searched_queries(self, market: str, max_age_hours: int = 24) -> set[str]:
        cutoff = (datetime.now() - timedelta(hours=max_age_hours)).isoformat(timespec="seconds")
        rows = self.conn.execute(
            "SELECT query FROM searched_queries WHERE market = ? AND searched_at >= ?",
            (market, cutoff),
        ).fetchall()
        return {r["query"] for r in rows}

    def save_searched_queries(self, market: str, results: list[tuple[str, int]]) -> None:
        if not results:
            return
        now_iso = datetime.now().isoformat(timespec="seconds")
        cur = self.conn.cursor()
        for q, cnt in results:
            cur.execute(
                """
                INSERT INTO searched_queries (market, query, found_count, searched_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(market, query) DO UPDATE SET
                    found_count=excluded.found_count,
                    searched_at=excluded.searched_at
                """,
                (market, q, cnt, now_iso),
            )
        self.conn.commit()

    def load_notified_deals(self) -> dict[str, float]:
        rows = self.conn.execute("SELECT deal_key, price FROM notified_deals").fetchall()
        return {r["deal_key"]: float(r["price"]) for r in rows}

    def save_notified_deals(self, items: list[tuple[str, float]]) -> None:
        if not items:
            return
        now_iso = datetime.now().isoformat(timespec="seconds")
        cur = self.conn.cursor()
        for key, price in items:
            cur.execute(
                """
                INSERT INTO notified_deals (deal_key, price, notified_at)
                VALUES (?, ?, ?)
                ON CONFLICT(deal_key) DO UPDATE SET
                    price=excluded.price,
                    notified_at=excluded.notified_at
                """,
                (key, float(price), now_iso),
            )
        self.conn.commit()

    def log_market_run(self, res: MarketRunResult) -> None:
        self.conn.execute(
            """
            INSERT INTO market_runs (
                run_at, market, source, status, raw_count, kept_count,
                filtered_json, duration_sec, note
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                datetime.now().isoformat(timespec="seconds"),
                res.market,
                res.source,
                res.status,
                res.raw_count,
                res.kept_count,
                json.dumps(res.filtered_counts, ensure_ascii=False),
                round(res.duration_sec, 2),
                res.note,
            ),
        )
        self.conn.commit()

    def delete_offers_by_keys(self, keys: list[tuple[str, str, str, str]]) -> None:
        if not keys:
            return
        cur = self.conn.cursor()
        for market, norm_key, status, cond_type in keys:
            cur.execute(
                "DELETE FROM offers WHERE market=? AND normalized_key=? AND status=? AND condition_type=?",
                (market, norm_key, status, cond_type),
            )
        self.conn.commit()

    def load_latest_market_runs(self) -> list[MarketRunResult]:
        rows = self.conn.execute(
            """
            SELECT m1.* FROM market_runs m1
            INNER JOIN (
                SELECT market, source, MAX(id) AS max_id
                FROM market_runs
                GROUP BY market, source
            ) m2 ON m1.id = m2.max_id
            ORDER BY m1.id ASC
            """
        ).fetchall()
        out: list[MarketRunResult] = []
        for r in rows:
            out.append(
                MarketRunResult(
                    market=r["market"],
                    source=r["source"],
                    status=r["status"],
                    raw_count=r["raw_count"],
                    kept_count=r["kept_count"],
                    filtered_counts=json.loads(r["filtered_json"] or "{}"),
                    duration_sec=r["duration_sec"],
                    note=r["note"],
                )
            )
        return out

    def close(self) -> None:
        self.conn.close()
