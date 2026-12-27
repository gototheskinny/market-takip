from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from enum import Enum
from typing import Optional


class ConditionType(str, Enum):
    CASH_SINGLE = "CASH_SINGLE"
    CARD_REQUIRED = "CARD_REQUIRED"
    BASKET_THRESHOLD = "BASKET_THRESHOLD"
    MULTI_BUY = "MULTI_BUY"
    POINTS_CASHBACK = "POINTS_CASHBACK"


class OfferStatus(str, Enum):
    ACTIVE = "ACTIVE"
    ENDING_TODAY = "ENDING_TODAY"
    UPCOMING = "UPCOMING"


@dataclass
class Offer:
    market: str
    source: str
    product_name: str
    brand: str
    gram_or_ml: Optional[float]
    unit_kind: str  # "g" or "ml"
    regular_price: Optional[float]
    checkout_price: float
    effective_unit_price: float
    tl_per_kg_or_l: Optional[float]
    discount_pct_own: Optional[float]
    condition_type: ConditionType
    condition_text: str
    min_qty: int = 1
    status: OfferStatus = OfferStatus.ACTIVE
    valid_from: Optional[date] = None
    valid_to: Optional[date] = None
    url: str = ""
    poster_url: str = ""
    normalized_key: str = ""
    is_snack_baseline: bool = False
    extreme_only: bool = False

    @property
    def condition_label_tr(self) -> str:
        mapping = {
            ConditionType.CASH_SINGLE: "Tekli Peşin",
            ConditionType.CARD_REQUIRED: "Kart Şartlı",
            ConditionType.BASKET_THRESHOLD: "Sepet Limiti",
            ConditionType.MULTI_BUY: f"Çoklu Alım ({self.min_qty} ad.)",
            ConditionType.POINTS_CASHBACK: f"Puan İadesi ({self.min_qty} ad.)",
        }
        base = mapping.get(self.condition_type, self.condition_type.value)
        if self.condition_text and self.condition_text.lower() not in base.lower():
            return f"{base} · {self.condition_text}"
        return base


@dataclass
class MarketRunResult:
    market: str
    source: str
    status: str  # OK | PARTIAL | BLOCKED | SKIPPED | ERROR
    offers: list[Offer] = field(default_factory=list)
    pending_posters: list[dict] = field(default_factory=list)
    scanned_brochures: list[dict] = field(default_factory=list)
    raw_count: int = 0
    kept_count: int = 0
    filtered_counts: dict[str, int] = field(default_factory=dict)
    duration_sec: float = 0.0
    note: str = ""


@dataclass
class GetirCampaign:
    title: str
    kind: str  # BASKET_DISCOUNT | FREE_DELIVERY | PRODUCT | OTHER
    free_delivery: bool = False
    min_basket: Optional[float] = None
    discount_tl: Optional[float] = None
    discount_pct: Optional[int] = None
    condition: str = ""
    valid_text: str = ""
    raw_text: str = ""
    address: str = ""
    delivery_eta: str = ""
    source: str = ""
    service: str = "getir"


@dataclass
class EvaluatedOffer:
    offer: Offer
    tier: str  # EXTREME | YETERSIZ | ZAYIF | KARSILASTIRILAMADI | OTHER
    cheapest_rival_market: Optional[str] = None
    cheapest_rival_product: Optional[str] = None
    cheapest_rival_unit_price: Optional[float] = None
    cheapest_rival_tl_per_kg: Optional[float] = None
    cheapest_rival_condition: Optional[ConditionType] = None
    cheapest_rival_pack_count: int = 1
    cheapest_rival_pack_label: str = ""
    cheapest_rival_equiv_price: Optional[float] = None
    diff_pct: Optional[float] = None  # negative = cheaper than rival
    history_avg_tl_per_kg: Optional[float] = None
    note: str = ""
    upcoming_verdict: str = ""  # BEKLE (EXTREME) | BEKLE (İNDİRİMLİ) | İLGİ ÇEKİCİ · TAKİP ET | MAKUL · TAKİP ET | TAKİP ET | FAHİŞ / BEKLEME
    is_featured: bool = False
    interest_tag: str = ""
    history_min_tl_per_kg: Optional[float] = None
    history_diff_pct: Optional[float] = None
    is_historic_low: bool = False
    history_source: str = ""
