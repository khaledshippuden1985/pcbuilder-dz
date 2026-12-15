#!/usr/bin/env python3
"""Automated Multi-Region Telegram Hardware Deals Bot for PC Builder AR.

Publishes daily curated hardware highlight cards across 4 regional topics
(Saudi Arabia, UAE, Egypt, Maghreb DZ/MA/TN) in https://t.me/pcbuilder_ar_deals
with Phase-2 hooks for live AliExpress Hot-Deals API & Promo Codes topic (120).
"""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import sys
import time
import urllib.parse
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests

ROOT_DIR = Path(__file__).resolve().parent.parent
QUEUE_PATH = ROOT_DIR / "data" / "telegram_deals_queue.json"

SITE_BASE_URL = "https://pcbuilder-ar.pages.dev"
TELEGRAM_GROUP_URL = "https://t.me/pcbuilder_ar_deals"
TELEGRAM_API_BASE = "https://api.telegram.org"

GEMINI_API_BASE = "https://generativelanguage.googleapis.com/v1beta"
GEMINI_MODELS_URL = f"{GEMINI_API_BASE}/models"
PREFERRED_FLASH_MODELS = (
    "gemini-3.5-flash",
    "gemini-3.5-flash-lite",
    "gemini-3-flash",
    "gemini-flash-latest",
)
EXCLUDED_MODEL_TOKENS = ("embedding", "imagen", "veo", "tts", "audio", "vision")
FALLBACK_PRO_MODEL = "gemini-pro-latest"
MAX_CANDIDATE_MODELS = 6
TELEGRAM_RATE_LIMIT_DELAY_SECONDS = 2.0

REGION_ORDER = ("SA", "AE", "EG", "MAGHREB")

CATEGORY_EMOJI_MAP = {
    "معالجات": "🧠",
    "كروت شاشة": "🎮",
    "تخزين سريع": "⚡",
    "رامات": "💾",
    "لوحات أم": "🔌",
    "ملحقات قيمنق": "🖱️",
    "شاشات قيمنق": "🖥️",
}

FORBIDDEN_PRICE_PATTERN = re.compile(
    r"(?:"
    r"[\$€£]"
    r"|\b(?:USD|SAR|AED|EGP|DZD|MAD|TND)\b"
    r"|ريال|درهم|جنيه|دينار|دولار|أورو|يورو"
    r")",
    flags=re.IGNORECASE,
)

PLACEHOLDER_AFFILIATE_VALUES = {
    "",
    "YOUR_SA_TAG",
    "YOUR_AE_TAG",
    "YOUR_EG_TAG",
    "YOUR_US_TAG",
}


class _ModelFallbackError(RuntimeError):
    """Internal signal to fall back immediately to the next candidate Gemini model."""


@dataclass(frozen=True)
class BotConfig:
    """Runtime configuration loaded from environment variables / GitHub Secrets."""

    telegram_bot_token: str
    telegram_chat_id: str
    topic_id_sa: int
    topic_id_ae: int
    topic_id_eg: int
    topic_id_maghreb: int
    topic_id_coupons: int
    gemini_api_key: str
    amazon_sa_tag: str
    amazon_ae_tag: str
    amazon_eg_tag: str
    admitad_aliexpress_base: str
    aliexpress_app_key: str
    aliexpress_app_secret: str


@dataclass(frozen=True)
class RegionStoreLinks:
    """Resolved regional Telegram topic ID, badge, and store links."""

    region: str
    topic_id: int
    header_badge: str
    primary_label: str
    primary_url: str
    secondary_links: tuple[tuple[str, str], ...]


def _clean_env(name: str, default: str = "") -> str:
    value = os.environ.get(name, default).strip()
    return value


def _clean_affiliate_tag(name: str) -> str:
    value = _clean_env(name)
    if value in PLACEHOLDER_AFFILIATE_VALUES:
        return ""
    return value


def _parse_topic_id(env_name: str, default: int) -> int:
    raw = _clean_env(env_name)
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ValueError(f"Environment variable {env_name} must be an integer, got {raw!r}.") from exc


def load_config() -> BotConfig:
    """Load required and optional credentials from environment variables."""
    return BotConfig(
        telegram_bot_token=_clean_env("TELEGRAM_BOT_TOKEN"),
        telegram_chat_id=_clean_env("TELEGRAM_CHAT_ID"),
        topic_id_sa=_parse_topic_id("TOPIC_ID_SA", 112),
        topic_id_ae=_parse_topic_id("TOPIC_ID_AE", 113),
        topic_id_eg=_parse_topic_id("TOPIC_ID_EG", 111),
        topic_id_maghreb=_parse_topic_id("TOPIC_ID_MAGHREB", 114),
        topic_id_coupons=_parse_topic_id("TOPIC_ID_COUPONS", 120),
        gemini_api_key=_clean_env("GEMINI_API_KEY"),
        amazon_sa_tag=_clean_affiliate_tag("AMAZON_SA_TAG"),
        amazon_ae_tag=_clean_affiliate_tag("AMAZON_AE_TAG"),
        amazon_eg_tag=_clean_affiliate_tag("AMAZON_EG_TAG"),
        admitad_aliexpress_base=_clean_env("ADMITAD_ALIEXPRESS_BASE"),
        aliexpress_app_key=_clean_env("ALIEXPRESS_APP_KEY"),
        aliexpress_app_secret=_clean_env("ALIEXPRESS_APP_SECRET"),
    )


def _redact_secrets(text: str, config: BotConfig | None = None) -> str:
    """Redact API keys and bot tokens from diagnostic messages."""
    sanitized = re.sub(r"([?&]key=)[^&\s]+", r"\1[REDACTED]", text)
    sanitized = re.sub(r"(bot)[^/\s]+", r"\1[REDACTED]", sanitized)
    if config:
        for secret in (
            config.gemini_api_key,
            config.telegram_bot_token,
            config.aliexpress_app_secret,
        ):
            if secret:
                sanitized = sanitized.replace(secret, "[REDACTED]")
    return sanitized


def load_deals_queue(path: Path = QUEUE_PATH) -> list[dict[str, Any]]:
    """Load the hardware deals queue from JSON."""
    if not path.exists():
        raise FileNotFoundError(f"Missing deals queue file: {path}")
    with path.open("r", encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, list) or not data:
        raise ValueError(f"Deals queue at {path} must be a non-empty JSON array.")
    return data


def save_deals_queue(items: list[dict[str, Any]], path: Path = QUEUE_PATH) -> None:
    """Persist the hardware deals queue cleanly in UTF-8."""
    with path.open("w", encoding="utf-8", newline="\n") as fh:
        json.dump(items, fh, ensure_ascii=False, indent=2)
        fh.write("\n")


def _parse_iso_timestamp(value: str) -> datetime:
    normalized = value.strip()
    if normalized.endswith("Z"):
        normalized = normalized[:-1] + "+00:00"
    dt = datetime.fromisoformat(normalized)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def _deal_sort_key(indexed_item: tuple[int, dict[str, Any]]) -> tuple[int, datetime, int]:
    """Order unposted items first (preserving queue order), then oldest posted items."""
    idx, item = indexed_item
    last_posted = item.get("last_posted_at")
    if not last_posted:
        return (0, datetime.min.replace(tzinfo=timezone.utc), idx)
    return (1, _parse_iso_timestamp(str(last_posted)), int(item.get("id", idx)))


def pick_next_deals(
    items: list[dict[str, Any]],
    count: int = len(REGION_ORDER),
    item_id: int | None = None,
) -> list[dict[str, Any]]:
    """Select `count` distinct unposted/oldest items from the queue (one per region)."""
    if count <= 0:
        return []
    if len(items) < count:
        raise ValueError(
            f"Deals queue must contain at least {count} distinct items, found {len(items)}."
        )

    ordered = [item for _, item in sorted(enumerate(items), key=_deal_sort_key)]
    selected: list[dict[str, Any]] = []
    seen_ids: set[int] = set()

    if item_id is not None:
        matched = next((item for item in items if int(item.get("id", -1)) == item_id), None)
        if matched is None:
            raise ValueError(f"No hardware item found with id={item_id}.")
        selected.append(matched)
        seen_ids.add(int(matched.get("id", -1)))

    for item in ordered:
        if len(selected) >= count:
            break
        current_id = int(item.get("id", -1))
        if current_id in seen_ids:
            continue
        selected.append(item)
        seen_ids.add(current_id)

    return selected


def pick_next_deal(items: list[dict[str, Any]], item_id: int | None = None) -> dict[str, Any]:
    """Select a single requested, unposted, or oldest posted item."""
    return pick_next_deals(items, count=1, item_id=item_id)[0]


def _clean_search_query(product_name: str) -> str:
    cleaned = re.sub(r"\s+", " ", product_name).strip()
    return cleaned or "PC Hardware"


def build_amazon_search_url(domain: str, product_name: str, associate_tag: str = "") -> str:
    """Build a regional Amazon search URL with optional affiliate tag."""
    query = urllib.parse.quote_plus(_clean_search_query(product_name))
    base_url = f"https://www.{domain}/s?k={query}"
    tag = associate_tag.strip()
    if tag and tag not in PLACEHOLDER_AFFILIATE_VALUES:
        return f"{base_url}&tag={urllib.parse.quote_plus(tag)}"
    return base_url


def build_noon_search_url(country_slug: str, product_name: str) -> str:
    """Build a regional Noon search URL (saudi-ar, uae-ar, egypt-ar)."""
    query = urllib.parse.quote_plus(_clean_search_query(product_name))
    return f"https://www.noon.com/{country_slug}/search/?q={query}"


def build_microless_search_url(product_name: str) -> str:
    """Build a Microless UAE search URL."""
    query = urllib.parse.quote_plus(_clean_search_query(product_name))
    return f"https://uae.microless.com/search/?q={query}"


def build_aliexpress_search_url(product_name: str, admitad_base: str = "") -> str:
    """Build an AliExpress search URL, wrapped in Admitad deeplink when configured."""
    query = urllib.parse.quote_plus(_clean_search_query(product_name))
    raw_url = f"https://www.aliexpress.com/wholesale?SearchText={query}"
    base = admitad_base.strip()
    if not base:
        return raw_url
    if raw_url.startswith(base):
        return raw_url
    return f"{base}{urllib.parse.quote(raw_url, safe='')}"


def build_regional_store_links(
    region: str,
    product_name: str,
    config: BotConfig,
) -> RegionStoreLinks:
    """Resolve topic ID, header badge, and store URLs for a target region."""
    if region == "SA":
        return RegionStoreLinks(
            region="SA",
            topic_id=config.topic_id_sa,
            header_badge="[متجر Amazon.sa 🇸🇦]",
            primary_label="Amazon.sa",
            primary_url=build_amazon_search_url("amazon.sa", product_name, config.amazon_sa_tag),
            secondary_links=(("Noon SA", build_noon_search_url("saudi-ar", product_name)),),
        )
    if region == "AE":
        return RegionStoreLinks(
            region="AE",
            topic_id=config.topic_id_ae,
            header_badge="[متجر Amazon.ae 🇦🇪]",
            primary_label="Amazon.ae",
            primary_url=build_amazon_search_url("amazon.ae", product_name, config.amazon_ae_tag),
            secondary_links=(
                ("Microless", build_microless_search_url(product_name)),
                ("Noon AE", build_noon_search_url("uae-ar", product_name)),
            ),
        )
    if region == "EG":
        return RegionStoreLinks(
            region="EG",
            topic_id=config.topic_id_eg,
            header_badge="[متجر Amazon.eg 🇪🇬]",
            primary_label="Amazon.eg",
            primary_url=build_amazon_search_url("amazon.eg", product_name, config.amazon_eg_tag),
            secondary_links=(("Noon EG", build_noon_search_url("egypt-ar", product_name)),),
        )
    if region == "MAGHREB":
        return RegionStoreLinks(
            region="MAGHREB",
            topic_id=config.topic_id_maghreb,
            header_badge="[متجر AliExpress شحن دولي 🇩🇿🇲🇦🇹🇳]",
            primary_label="AliExpress",
            primary_url=build_aliexpress_search_url(
                product_name, config.admitad_aliexpress_base
            ),
            secondary_links=(),
        )
    raise ValueError(f"Unsupported region key: {region!r}")


def is_aliexpress_live_api_ready(config: BotConfig) -> bool:
    """Return True when Phase-2 AliExpress Open Platform credentials are configured."""
    return bool(config.aliexpress_app_key and config.aliexpress_app_secret)


def fetch_aliexpress_hot_deals_phase2(
    config: BotConfig,
    keywords: str | None = None,
    limit: int = 5,
) -> list[dict[str, Any]]:
    """Phase-2 hook for live AliExpress Affiliate Hot-Deals & Promo API fetching.

    Returns an empty list cleanly until ALIEXPRESS_APP_KEY and ALIEXPRESS_APP_SECRET
    are configured as GitHub Secrets.
    """
    if not is_aliexpress_live_api_ready(config):
        return []

    # Phase 2 integration point:
    # Sign & call AliExpress Affiliate API (`aliexpress.affiliate.hotproduct.query`)
    # using config.aliexpress_app_key / config.aliexpress_app_secret and map
    # live discounted items + promo codes for TOPIC_ID_MAGHREB and TOPIC_ID_COUPONS.
    _ = (keywords, limit)
    return []


def _flash_sort_key(model_name: str) -> tuple[int, int, int, int, str]:
    """Rank discovered flash models so standard text models precede specialized variants."""
    lower = model_name.lower()
    is_non_text = int(
        any(tok in lower for tok in ("image", "tts", "audio", "robotics", "computer-use", "live"))
    )
    if "3.5" in lower:
        version_tier = 0
    elif "3.0" in lower or "gemini-3" in lower:
        version_tier = 1
    elif "2.5" in lower:
        version_tier = 2
    elif "2.0" in lower:
        version_tier = 3
    elif "1.5" in lower:
        version_tier = 4
    else:
        version_tier = 5
    is_lite = int("lite" in lower)
    is_preview = int("preview" in lower or "exp" in lower)
    return (is_non_text, version_tier, is_lite, is_preview, lower)


def select_gemini_models(api_key: str) -> list[str]:
    """Query v1beta/models and return up to 6 prioritized generateContent models."""
    available_models: list[str] = []
    try:
        page_token: str | None = None
        while True:
            request_kwargs: dict[str, Any] = {"timeout": 30}
            if page_token:
                request_kwargs["params"] = {"pageToken": page_token}
            response = requests.get(f"{GEMINI_MODELS_URL}?key={api_key}", **request_kwargs)
            response.raise_for_status()
            data = response.json()
            for entry in data.get("models") or []:
                methods = entry.get("supportedGenerationMethods") or []
                if "generateContent" not in methods:
                    continue
                raw_name = str(entry.get("name", "")).strip()
                if not raw_name:
                    continue
                model_id = raw_name[len("models/") :] if raw_name.startswith("models/") else raw_name
                if model_id and model_id not in available_models:
                    available_models.append(model_id)
            page_token = data.get("nextPageToken")
            if not page_token:
                break
    except Exception as exc:  # noqa: BLE001
        safe_exc = re.sub(r"([?&]key=)[^&\s]+", r"\1[REDACTED]", str(exc))
        print(f"⚠️ Failed to list Gemini models dynamically ({safe_exc}); using default fallback list.")
        return [*PREFERRED_FLASH_MODELS, FALLBACK_PRO_MODEL][:MAX_CANDIDATE_MODELS]

    available_set = set(available_models)
    selected: list[str] = []

    for preferred in PREFERRED_FLASH_MODELS:
        if preferred in available_set and preferred not in selected:
            selected.append(preferred)

    other_flash = sorted(
        (
            m
            for m in available_models
            if m not in selected
            and ("flash" in m.lower() or "gemini-3" in m.lower())
            and not any(tok in m.lower() for tok in EXCLUDED_MODEL_TOKENS)
        ),
        key=_flash_sort_key,
    )
    selected.extend(other_flash)

    if FALLBACK_PRO_MODEL in available_set and FALLBACK_PRO_MODEL not in selected:
        selected.append(FALLBACK_PRO_MODEL)

    if not selected:
        selected.append(FALLBACK_PRO_MODEL)

    return selected[:MAX_CANDIDATE_MODELS]


def build_gemini_prompt(item: dict[str, Any]) -> str:
    """Build the Arabic copywriting prompt for a hardware item."""
    return f"""أنت خبير عتاد حواسيب (PC Hardware) تكتب بطاقات تقنية مختصرة واحترافية لقناة تيليجرام التابعة لموقع «مُجمّع الحواسيب الذكي» ({SITE_BASE_URL}).

المطلوب إنشاء بطاقة إبراز تقنية جذابة باللغة العربية للمنتج التالي:
- اسم المنتج: {item['product_name']}
- التصنيف: {item['category']}
- أبرز المواصفات: {item['highlight_specs']}

القواعد الصارمة:
1. **ممنوع تماماً ذكر أي أسعار ثابتة أو أرقام عملات** (لا تذكر الدولار $ أو الريال أو الدرهم أو الجنيه أو الدينار أو أي سعر رقمي). بدلاً من ذلك وضّح الفئة: «الفئة الاقتصادية» أو «الفئة المتوسطة» أو «الفئة الاحترافية / العليا».
2. **الأسلوب والطول**: اكتب بعربية تقنية واضحة وجذابة مع الحفاظ على المصطلحات الإنجليزية الدقيقة (مثل PCIe, NVMe, DDR5, AM5, DLSS, IPS).
3. **محتوى JSON حصراً**:
   - `headline_hook`: سطر ترحيبي تقني قصير وجذاب (بدون أسعار).
   - `bullets`: مصفوفة تحتوي على 3 أو 4 نقاط موجزة، تبدأ كل نقطة بإيموجي مناسب وتبرز القيمة والأداء الفعلي للقطعة.
   - `target_tier`: سطر يوضح الفئة المستهدفة والدقة أو الاستخدام الأنسب (مثال: الفئة المتوسطة • ألعاب 1080p/1440p).
   - `compatibility_note`: جملة واحدة واضحة حول التوافقية (المقبس، نوع الرام، الباور، أو حجم الكيس/الشاشة).
   - `regional_tips`: كائن يحتوي على 4 مفاتيح (`SA`, `AE`, `EG`, `MAGHREB`)، لكل مفتاح نصيحة شراء («نصيحة الشراء») قصيرة من سطر واحد **تركّز حصراً على مزايا الشراء عبر المتاجر الإلكترونية فقط** (الضمان الرسمي، تقييم البائع الموثوق، الشحن السريع أو المجاني، وسياسة الاسترجاع على Amazon أو Noon أو Microless أو AliExpress)، و**ممنوع تماماً ذكر أي مولات أو أسواق أو محلات كمبيوتر محلية على أرض الواقع** (بدون أي أسعار أو عملات)."""


def strip_markdown_fences(raw_text: str) -> str:
    """Remove accidental markdown code fences around JSON responses."""
    cleaned = raw_text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    return cleaned.strip()


def validate_ai_card(payload: dict[str, Any]) -> None:
    """Validate structured Gemini copy and enforce the zero-price rule."""
    required = ("headline_hook", "bullets", "target_tier", "compatibility_note", "regional_tips")
    for field in required:
        if field not in payload or not payload[field]:
            raise ValueError(f"Generated JSON missing or empty field: '{field}'")

    bullets = payload["bullets"]
    if not isinstance(bullets, list) or not (3 <= len(bullets) <= 4):
        raise ValueError("Field 'bullets' must contain 3 to 4 items.")
    if any(not isinstance(b, str) or not b.strip() for b in bullets):
        raise ValueError("All entries in 'bullets' must be non-empty strings.")

    tips = payload["regional_tips"]
    if not isinstance(tips, dict):
        raise ValueError("Field 'regional_tips' must be an object.")
    for region in REGION_ORDER:
        if not str(tips.get(region, "")).strip():
            raise ValueError(f"Field 'regional_tips' missing text for region '{region}'.")

    all_strings = [
        str(payload["headline_hook"]),
        *[str(b) for b in bullets],
        str(payload["target_tier"]),
        str(payload["compatibility_note"]),
        *[str(tips[r]) for r in REGION_ORDER],
    ]
    for text in all_strings:
        if FORBIDDEN_PRICE_PATTERN.search(text):
            raise ValueError("Generated copy violated zero-fixed-prices policy.")


def call_gemini_api(
    item: dict[str, Any],
    api_key: str,
    candidate_models: list[str] | None = None,
) -> dict[str, Any]:
    """Call Gemini REST API with dynamic model discovery, fallback, and retries."""
    payload = {
        "contents": [{"parts": [{"text": build_gemini_prompt(item)}]}],
        "generationConfig": {
            "temperature": 0.55,
            "topP": 0.9,
            "responseMimeType": "application/json",
            "responseSchema": {
                "type": "OBJECT",
                "properties": {
                    "headline_hook": {"type": "STRING"},
                    "bullets": {
                        "type": "ARRAY",
                        "items": {"type": "STRING"},
                    },
                    "target_tier": {"type": "STRING"},
                    "compatibility_note": {"type": "STRING"},
                    "regional_tips": {
                        "type": "OBJECT",
                        "properties": {
                            "SA": {"type": "STRING"},
                            "AE": {"type": "STRING"},
                            "EG": {"type": "STRING"},
                            "MAGHREB": {"type": "STRING"},
                        },
                        "required": ["SA", "AE", "EG", "MAGHREB"],
                    },
                },
                "required": [
                    "headline_hook",
                    "bullets",
                    "target_tier",
                    "compatibility_note",
                    "regional_tips",
                ],
            },
        },
    }

    if candidate_models is None:
        candidate_models = select_gemini_models(api_key)
        print(f"🔎 Selected Gemini candidate models: {', '.join(candidate_models)}")

    last_error: Exception | None = None
    for model_idx, model_name in enumerate(candidate_models):
        has_fallback = model_idx < len(candidate_models) - 1
        endpoint = f"{GEMINI_API_BASE}/models/{model_name}:generateContent"
        print(f"🤖 Calling Gemini model: {model_name}")

        for attempt in range(1, 4):
            try:
                response = requests.post(
                    endpoint,
                    params={"key": api_key},
                    headers={"Content-Type": "application/json"},
                    json=payload,
                    timeout=60,
                )
                if response.status_code == 404:
                    raise _ModelFallbackError(
                        f"Gemini model '{model_name}' returned HTTP 404: {response.text[:300]}"
                    )
                if response.status_code == 429:
                    msg = f"Gemini model '{model_name}' returned HTTP 429: {response.text[:300]}"
                    if has_fallback:
                        raise _ModelFallbackError(msg)
                    raise RuntimeError(msg)
                if response.status_code in {500, 502, 503, 504}:
                    raise RuntimeError(
                        f"Transient Gemini API HTTP {response.status_code}: {response.text[:300]}"
                    )
                response.raise_for_status()
                data = response.json()
                candidates = data.get("candidates") or []
                if not candidates:
                    raise RuntimeError(f"Gemini returned no candidates: {json.dumps(data)[:400]}")
                parts = candidates[0].get("content", {}).get("parts", [])
                raw_text = "".join(part.get("text", "") for part in parts).strip()
                parsed = json.loads(strip_markdown_fences(raw_text))
                validate_ai_card(parsed)
                return parsed
            except _ModelFallbackError as exc:
                last_error = exc
                if has_fallback:
                    print(f"⚠️ {exc}. Falling back to next model...")
                break
            except Exception as exc:  # noqa: BLE001
                safe_msg = re.sub(r"([?&]key=)[^&\s]+", r"\1[REDACTED]", str(exc))
                last_error = RuntimeError(safe_msg)
                if attempt < 3:
                    wait_seconds = 2**attempt
                    print(
                        f"⚠️ Attempt {attempt} with '{model_name}' failed ({safe_msg}). "
                        f"Retrying in {wait_seconds}s..."
                    )
                    time.sleep(wait_seconds)

    raise RuntimeError(
        f"Gemini API generation failed across candidate models {candidate_models}: {last_error}"
    )


def create_mock_ai_card(item: dict[str, Any]) -> dict[str, Any]:
    """Generate deterministic Arabic hardware highlight copy for --dry-run checks."""
    specs_parts = [part.strip() for part in str(item["highlight_specs"]).split("•") if part.strip()]
    bullets = [
        f"⚙️ {specs_parts[0] if len(specs_parts) > 0 else item['product_name']}",
        f"🚀 {specs_parts[1] if len(specs_parts) > 1 else 'أداء ثابت وموثوق لتشغيل الألعاب والبرامج الحديثة'}",
        f"🛡️ {specs_parts[2] if len(specs_parts) > 2 else 'كفاءة عالية واستقرار حراري مناسب للاستخدام اليومي'}",
        "📊 يمكنك مقارنة البدائل وحساب التوافقية الكاملة مجاناً قبل الشراء",
    ]
    return {
        "headline_hook": f"ترشيح اليوم من فئة {item['category']} لبناء تجميعة متوازنة بدون عنق زجاجة",
        "bullets": bullets,
        "target_tier": "الفئة الاقتصادية إلى المتوسطة • أداء متوازن للألعاب وصناعة المحتوى",
        "compatibility_note": "تحقق من توافق المقبس واللوحة الأم وسعة مزود الطاقة عبر أداة الفحص الذكية قبل الطلب.",
        "regional_tips": {
            "SA": "تحقق من شارة البائع الرسمي والضمان والشحن السريع وسياسة الاسترجاع على Amazon.sa وNoon.",
            "AE": "قارن تقييم البائع وضمان الوكيل وخيارات التوصيل السريع والاسترجاع بين Amazon.ae وMicroless وNoon.",
            "EG": "اختر الشحن من البائع المعتمد وتأكد من سياسة الاسترجاع والضمان على Amazon.eg وNoon مصر.",
            "MAGHREB": "راجع تقييمات البائع ونسبة الطلبات المكتملة واختر الشحن المتتبع مع حماية المشتري على AliExpress.",
        },
    }


def format_regional_message_html(
    item: dict[str, Any],
    ai_card: dict[str, Any],
    links: RegionStoreLinks,
) -> str:
    """Format a Telegram HTML message tailored to a regional topic."""
    category = str(item["category"]).strip()
    emoji = CATEGORY_EMOJI_MAP.get(category, "🖥️")
    product_name_html = html.escape(str(item["product_name"]).strip(), quote=False)
    category_html = html.escape(category, quote=False)
    badge_html = html.escape(links.header_badge, quote=False)
    hook_html = html.escape(str(ai_card["headline_hook"]).strip(), quote=False)
    tier_html = html.escape(str(ai_card["target_tier"]).strip(), quote=False)
    compat_html = html.escape(str(ai_card["compatibility_note"]).strip(), quote=False)
    regional_tip = html.escape(str(ai_card["regional_tips"][links.region]).strip(), quote=False)

    bullet_lines = "\n".join(
        f"• {html.escape(str(bullet).strip(), quote=False)}" for bullet in ai_card["bullets"]
    )

    store_links_lines = [
        f'• <a href="{html.escape(links.primary_url, quote=True)}">'
        f"🛒 {html.escape(links.primary_label, quote=False)} — تحقق من السعر والتوفر</a>"
    ]
    for sec_label, sec_url in links.secondary_links:
        store_links_lines.append(
            f'• <a href="{html.escape(sec_url, quote=True)}">'
            f"🔎 بديل متاح: {html.escape(sec_label, quote=False)}</a>"
        )
    store_links_block = "\n".join(store_links_lines)

    return (
        f"<b>{badge_html}</b>\n"
        f"{emoji} <b>{category_html}</b> • <code>{product_name_html}</code>\n\n"
        f"✨ <b>{hook_html}</b>\n\n"
        f"{bullet_lines}\n\n"
        f"🎯 <b>الفئة المستهدفة:</b> {tier_html}\n"
        f"🧩 <b>التوافقية:</b> {compat_html}\n"
        f"💡 <b>نصيحة الشراء:</b> {regional_tip}\n\n"
        f"🔗 <b>روابط المتاجر المباشرة:</b>\n"
        f"{store_links_block}\n\n"
        f'🛠️ <b>اختبر تجميعتك واحسب الفريمات (FPS) مجاناً:</b>\n'
        f'<a href="{SITE_BASE_URL}">{SITE_BASE_URL}</a>'
    )


def build_inline_keyboard(primary_url: str) -> dict[str, Any]:
    """Build the Telegram inline keyboard markup for a deal post."""
    return {
        "inline_keyboard": [
            [{"text": "🛒 تحقق من السعر والتوفر الآن", "url": primary_url}],
            [{"text": "🛠️ افحص التوافقية في الموقع", "url": SITE_BASE_URL}],
        ]
    }


def build_telegram_payload(
    chat_id: str,
    item: dict[str, Any],
    ai_card: dict[str, Any],
    links: RegionStoreLinks,
) -> dict[str, Any]:
    """Build the full Telegram sendMessage JSON payload for a region."""
    return {
        "chat_id": chat_id,
        "message_thread_id": links.topic_id,
        "text": format_regional_message_html(item, ai_card, links),
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
        "reply_markup": build_inline_keyboard(links.primary_url),
    }


def build_coupons_topic_payload(
    chat_id: str,
    topic_id_coupons: int,
    promo_title: str,
    promo_lines: list[str],
    target_url: str,
) -> dict[str, Any]:
    """Phase-2 helper for publishing verified promo codes to TOPIC_ID_COUPONS (120)."""
    title_html = html.escape(promo_title.strip(), quote=False)
    lines_html = "\n".join(
        f"• {html.escape(line.strip(), quote=False)}" for line in promo_lines if line.strip()
    )
    text = (
        f"<b>[كوبونات وأكواد خصم الهاردوير 🎟️]</b>\n"
        f"🔥 <b>{title_html}</b>\n\n"
        f"{lines_html}\n\n"
        f'🛠️ افحص توافق قطعك قبل الدفع عبر: <a href="{SITE_BASE_URL}">{SITE_BASE_URL}</a>'
    )
    return {
        "chat_id": chat_id,
        "message_thread_id": topic_id_coupons,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
        "reply_markup": build_inline_keyboard(target_url),
    }


def send_telegram_message(config: BotConfig, payload: dict[str, Any]) -> dict[str, Any]:
    """Send a formatted message to a Telegram Forum Topic via Bot API."""
    endpoint = f"{TELEGRAM_API_BASE}/bot{config.telegram_bot_token}/sendMessage"
    try:
        response = requests.post(endpoint, json=payload, timeout=30)
        response.raise_for_status()
        data = response.json()
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(_redact_secrets(f"Telegram API request failed: {exc}", config)) from exc

    if not data.get("ok"):
        raise RuntimeError(
            _redact_secrets(f"Telegram API returned error: {json.dumps(data, ensure_ascii=False)}", config)
        )
    return data


def validate_live_credentials(config: BotConfig) -> None:
    """Ensure required secrets exist before running in live publish mode."""
    missing = []
    if not config.telegram_bot_token:
        missing.append("TELEGRAM_BOT_TOKEN")
    if not config.telegram_chat_id:
        missing.append("TELEGRAM_CHAT_ID")
    if not config.gemini_api_key:
        missing.append("GEMINI_API_KEY")
    if missing:
        raise RuntimeError(
            f"Missing required environment variable(s) for live run: {', '.join(missing)}"
        )


def run_dry_run(config: BotConfig, region_deals: list[tuple[str, dict[str, Any]]]) -> int:
    """Validate URL builders, formatting, and payloads across 4 distinct items."""
    chat_id_preview = config.telegram_chat_id or "-1000000000000"
    selected_ids = [int(item["id"]) for _, item in region_deals]
    assert len(set(selected_ids)) == len(REGION_ORDER), "Expected 4 distinct items across regions."

    print(
        "🧪 DRY-RUN | Selected 4 distinct items: "
        + ", ".join(f"{region}=#{item['id']}" for region, item in region_deals)
    )
    print(
        "🔧 Affiliate status | "
        f"SA_TAG={'SET' if config.amazon_sa_tag else 'FALLBACK'} | "
        f"AE_TAG={'SET' if config.amazon_ae_tag else 'FALLBACK'} | "
        f"EG_TAG={'SET' if config.amazon_eg_tag else 'FALLBACK'} | "
        f"ADMITAD_ALI={'SET' if config.admitad_aliexpress_base else 'FALLBACK'} | "
        f"ALI_LIVE_API={'READY' if is_aliexpress_live_api_ready(config) else 'PHASE2_STANDBY'} | "
        f"COUPONS_TOPIC={config.topic_id_coupons}"
    )

    for region, item in region_deals:
        ai_card = create_mock_ai_card(item)
        links = build_regional_store_links(region, item["product_name"], config)
        payload = build_telegram_payload(chat_id_preview, item, ai_card, links)
        buttons = payload["reply_markup"]["inline_keyboard"]
        assert payload["parse_mode"] == "HTML"
        assert payload["disable_web_page_preview"] is True
        assert isinstance(payload["message_thread_id"], int)
        assert len(buttons) == 2
        assert buttons[0][0]["text"] == "🛒 تحقق من السعر والتوفر الآن"
        assert buttons[1][0]["text"] == "🛠️ افحص التوافقية في الموقع"
        assert links.header_badge in payload["text"]
        assert SITE_BASE_URL in payload["text"]

        print("=" * 72)
        print(
            f"Region: {region} | Item #{item['id']}: {item['product_name']} ({item['category']}) | "
            f"Thread ID: {payload['message_thread_id']} | Badge: {links.header_badge}"
        )
        print(f"Primary URL: {links.primary_url}")
        for sec_label, sec_url in links.secondary_links:
            print(f"Secondary URL ({sec_label}): {sec_url}")
        print("--- Message HTML ---")
        print(payload["text"])
        print("--- Inline Keyboard ---")
        print(json.dumps(payload["reply_markup"], ensure_ascii=False, indent=2))

    print("=" * 72)
    print("✅ Dry-run succeeded across all 4 regions with 4 distinct items (SA, AE, EG, MAGHREB).")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Publish daily multi-region PC hardware deals to Telegram Topics."
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview formatted messages, URLs, and inline keyboards without calling external APIs or modifying the queue.",
    )
    parser.add_argument(
        "--item-id",
        type=int,
        default=None,
        help="Optional specific item ID from data/telegram_deals_queue.json to include first.",
    )
    args = parser.parse_args()

    config = load_config()
    queue = load_deals_queue()
    deals = pick_next_deals(queue, count=len(REGION_ORDER), item_id=args.item_id)
    region_deals = list(zip(REGION_ORDER, deals))

    if args.dry_run:
        return run_dry_run(config, region_deals)

    validate_live_credentials(config)

    # Phase 2 hook check (returns [] cleanly while live API secrets are absent)
    _phase2_hot_deals = fetch_aliexpress_hot_deals_phase2(config)
    if _phase2_hot_deals:
        print(f"📦 Phase-2 AliExpress Hot-Deals fetched: {len(_phase2_hot_deals)} items.")

    candidate_models = select_gemini_models(config.gemini_api_key)
    print(f"🔎 Selected Gemini candidate models: {', '.join(candidate_models)}")

    posted_items: list[dict[str, Any]] = []
    try:
        for idx, (region, item) in enumerate(region_deals):
            print(
                f"📦 [{region}] Selected hardware item #{item['id']}: {item['product_name']} "
                f"({item['category']})"
            )
            print(f"🤖 [{region}] Generating Arabic hardware highlight card via Gemini API...")
            ai_card = call_gemini_api(
                item,
                config.gemini_api_key,
                candidate_models=candidate_models,
            )
            links = build_regional_store_links(region, item["product_name"], config)
            payload = build_telegram_payload(config.telegram_chat_id, item, ai_card, links)
            result = send_telegram_message(config, payload)
            msg_id = result.get("result", {}).get("message_id")
            posted_at = (
                datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
            )
            item["last_posted_at"] = posted_at
            posted_items.append(item)
            print(
                f"📨 Published {region} post for item #{item['id']} to thread {links.topic_id} "
                f"(message_id={msg_id})."
            )
            if idx < len(region_deals) - 1:
                time.sleep(TELEGRAM_RATE_LIMIT_DELAY_SECONDS)
    finally:
        if posted_items:
            save_deals_queue(queue)
            updated_ids = ", ".join(f"#{item['id']}" for item in posted_items)
            print(f"📝 Updated last_posted_at for items ({updated_ids}) in {QUEUE_PATH.name}.")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
