#!/usr/bin/env python3
"""Automated Daily Social Media Content Factory for PC Builder AR.

Selects the next viral Arabic PC hardware topic from `data/social_factory_queue.json`,
generates platform-tailored copy (Facebook Post + First Comment, Instagram Caption, X Post,
30s Reels/TikTok Script, and Visual Card Copy) via Google Gemini API, renders a 1080x1080
dark-slate & emerald social card at `builds/social_card_latest.png`, and delivers the complete
copy-paste package privately to the owner's Telegram DM or Admin Topic.
"""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests
from PIL import Image, ImageDraw, ImageFont

ROOT_DIR = Path(__file__).resolve().parent.parent
QUEUE_PATH = ROOT_DIR / "data" / "social_factory_queue.json"
CARD_OUTPUT_PATH = ROOT_DIR / "builds" / "social_card_latest.png"

SITE_BASE_URL = "https://pcbuilder-ar.pages.dev"
SITE_DOMAIN = "pcbuilder-ar.pages.dev"
TELEGRAM_GROUP_URL = "https://t.me/pcbuilder_ar_deals"
TELEGRAM_HANDLE = "@pcbuilder_ar_deals"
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

CARD_WIDTH = 1080
CARD_HEIGHT = 1080
MAX_X_POST_CHARS = 260
TELEGRAM_MESSAGE_CHAR_LIMIT = 3850
TELEGRAM_RATE_LIMIT_DELAY_SECONDS = 1.5

ANGLE_META: dict[str, dict[str, str]] = {
    "bottleneck": {
        "label_ar": "تحليل عنق الزجاجة والتوافق",
        "emoji": "⚡",
        "accent": "#10b981",
        "accent_light": "#34d399",
    },
    "buying_tip": {
        "label_ar": "فخاخ الشراء والنصائح الذكية",
        "emoji": "🛡️",
        "accent": "#10b981",
        "accent_light": "#6ee7b7",
    },
    "comparison": {
        "label_ar": "مواجهة القيمة والأداء",
        "emoji": "⚔️",
        "accent": "#10b981",
        "accent_light": "#34d399",
    },
    "budget_build": {
        "label_ar": "هندسة التجميع المتوازن",
        "emoji": "🧩",
        "accent": "#10b981",
        "accent_light": "#a7f3d0",
    },
}

HASHTAG_PATTERN = re.compile(r"(?<!\S)#[^\s#]+")

PLATFORM_HASHTAG_LIMITS: dict[str, tuple[int, int]] = {
    "facebook_post": (3, 5),
    "instagram_caption": (5, 8),
    "x_post": (1, 3),
}

DEFAULT_ANGLE_META = {
    "label_ar": "دليل الهاردوير الذكي",
    "emoji": "🖥️",
    "accent": "#10b981",
    "accent_light": "#34d399",
}

FORBIDDEN_PRICE_PATTERN = re.compile(
    r"(?:"
    r"[\$€£]"
    r"|\b(?:USD|SAR|AED|EGP|DZD|MAD|TND)\b"
    r"|ريال|درهم|جنيه|دينار|دولار|أورو|يورو"
    r")",
    flags=re.IGNORECASE,
)

FORBIDDEN_URL_PATTERN = re.compile(
    r"(?:https?://|www\.|t\.me/|pcbuilder-ar\.pages\.dev)",
    flags=re.IGNORECASE,
)

BROWSER_CANDIDATES = (
    Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
    Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
    Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
    Path(r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"),
)

BROWSER_BINARIES = (
    "google-chrome",
    "google-chrome-stable",
    "chromium",
    "chromium-browser",
    "msedge",
    "chrome",
)


class _ModelFallbackError(RuntimeError):
    """Internal signal to fall back immediately to the next candidate Gemini model."""


@dataclass(frozen=True)
class FactoryConfig:
    """Runtime configuration loaded from environment variables / GitHub Secrets."""

    gemini_api_key: str
    telegram_bot_token: str
    telegram_admin_id: str
    telegram_chat_id: str
    admin_topic_id: int | None


def _clean_env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _parse_optional_int(name: str) -> int | None:
    raw = _clean_env(name)
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError as exc:
        raise ValueError(f"Environment variable {name} must be an integer, got {raw!r}.") from exc


def load_config() -> FactoryConfig:
    """Load credentials and routing config from environment variables."""
    return FactoryConfig(
        gemini_api_key=_clean_env("GEMINI_API_KEY"),
        telegram_bot_token=_clean_env("TELEGRAM_BOT_TOKEN"),
        telegram_admin_id=_clean_env("TELEGRAM_ADMIN_ID"),
        telegram_chat_id=_clean_env("TELEGRAM_CHAT_ID"),
        admin_topic_id=_parse_optional_int("ADMIN_TOPIC_ID"),
    )


def resolve_telegram_target(config: FactoryConfig) -> tuple[str, int | None]:
    """Resolve the destination chat_id and optional message_thread_id.

    Prefers private DM delivery via `TELEGRAM_ADMIN_ID`. If `TELEGRAM_ADMIN_ID` is
    not set, falls back to `TELEGRAM_CHAT_ID` with optional `ADMIN_TOPIC_ID`.
    """
    if config.telegram_admin_id:
        return config.telegram_admin_id, config.admin_topic_id
    if config.telegram_chat_id:
        return config.telegram_chat_id, config.admin_topic_id
    return "", config.admin_topic_id


def _redact_secrets(text: str, config: FactoryConfig | None = None) -> str:
    """Redact API keys and bot tokens from diagnostic messages."""
    sanitized = re.sub(r"([?&]key=)[^&\s]+", r"\1[REDACTED]", text)
    sanitized = re.sub(r"(bot)[^/\s]+", r"\1[REDACTED]", sanitized)
    if config:
        for secret in (config.gemini_api_key, config.telegram_bot_token):
            if secret:
                sanitized = sanitized.replace(secret, "[REDACTED]")
    return sanitized


def load_queue(path: Path = QUEUE_PATH) -> list[dict[str, Any]]:
    """Load the viral hardware topics queue from JSON."""
    if not path.exists():
        raise FileNotFoundError(f"Missing social factory queue file: {path}")
    with path.open("r", encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, list) or not data:
        raise ValueError(f"Queue at {path} must be a non-empty JSON array.")
    return data


def save_queue(items: list[dict[str, Any]], path: Path = QUEUE_PATH) -> None:
    """Persist the updated queue cleanly in UTF-8."""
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


def _topic_sort_key(indexed_item: tuple[int, dict[str, Any]]) -> tuple[int, datetime, int]:
    """Order ungenerated topics first (preserving queue order), then oldest generated."""
    idx, item = indexed_item
    last_generated = item.get("last_generated_at")
    if not last_generated:
        return (0, datetime.min.replace(tzinfo=timezone.utc), idx)
    return (1, _parse_iso_timestamp(str(last_generated)), int(item.get("id", idx)))


def pick_next_topic(items: list[dict[str, Any]], topic_id: int | None = None) -> dict[str, Any]:
    """Select the requested topic ID or the next ungenerated/oldest topic."""
    if topic_id is not None:
        matched = next((item for item in items if int(item.get("id", -1)) == topic_id), None)
        if matched is None:
            raise ValueError(f"No topic found in queue with id={topic_id}.")
        return matched

    ordered = [item for _, item in sorted(enumerate(items), key=_topic_sort_key)]
    return ordered[0]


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


def build_gemini_prompt(topic: dict[str, Any]) -> str:
    """Build the Arabic multi-platform social content prompt for Gemini."""
    angle = str(topic.get("angle", "buying_tip"))
    angle_label = ANGLE_META.get(angle, DEFAULT_ANGLE_META)["label_ar"]
    return f"""أنت مهندس نمو ومختص عتاد حواسيب (PC Hardware) تدير المحتوى اليومي لمنصة «مُجمّع الحواسيب الذكي» (PC Builder AR: {SITE_BASE_URL}) وقناة صفقات الهاردوير العربية ({TELEGRAM_GROUP_URL}).

الموضوع المستهدف اليوم:
- العنوان الفيروسي (Hook): {topic['hook_title']}
- الزاوية التحريرية: {angle} ({angle_label})

القواعد الصارمة (يجب الالتزام بها 100%):
1. **سياسة انعدام الأسعار الثابتة (Zero Fixed Prices)**: ممنوع تماماً ذكر أي أسعار رقمية أو عملات مالية (لا تذكر `$` أو `USD` أو `SAR` أو `AED` أو `ريال` أو `درهم` أو `دينار` أو `جنيه` أو `دولار` أو `يورو`) في أي حقل من المخرجات. استخدم بدلاً منها مصطلحات الفئات مثل: «الفئة الاقتصادية»، «الفئة المتوسطة»، «الفئة العليا»، أو «الميزانية الذكية».
2. **اللغة العربية البيضاء التقنية (مفهومة لكل العرب)**: اكتب جميع المنشورات والتعليقات والكابشن والسكربتات ونصوص البطاقة بلغة عربية بيضاء تقنية سلسة ومفهومة لدى جميع العرب في كل الدول العربية. **ممنوع تماماً استخدام أي لهجة مصرية أو محلية أو عامية إقليمية** (مثل: «عايز»، «دلوقتي»، «إزاي»، «عشان»، «بتاع»، «كده»، «اللي»، «وش»، «حقك»، «ديال»، إلخ؛ واستبدلها بصياغات عربية بيضاء واضحة مثل: «تريد»، «الآن»، «كيف»، «لكي / بسبب»، «الخاص بـ»، «هكذا»، «الذي»، «يمكنك»). استخدم مصطلحات القيمرز الشائعة مثل: «كرت الشاشة»، «الفريمات»، «الرامات»، «الباور سبلاي»، «المعالج»، «التجميعة»، «عنق الزجاجة»، «اللوحة الأم»، مع الحفاظ على أسماء القطع والمصطلحات الإنجليزية الدقيقة (مثل RTX 5060, RX 9060 XT, Ryzen 5 5600, VRAM, PSU, DDR5, AM5, DLSS 4, FSR 4, 1080p, 1440p).
3. **هاشتاقات مخصصة لكل منصة (في نهاية كل منشور)**:
   - أضف في نهاية كل منشور سطراً مخصصاً للهاشتاقات المناسبة لموضوع المنشور وطبيعة المنصة وفق العدد المحدد بالضبط:
     * **فيسبوك (`facebook_post`)**: من **3 إلى 5 هاشتاقات** في نهاية المنشور (بعد السؤال المفتوح).
     * **إنستغرام (`instagram_caption`)**: من **5 إلى 8 هاشتاقات** في نهاية الكابشن.
     * **إكس (`x_post`)**: من **1 إلى 3 هاشتاقات** في نهاية التغريدة.
   - استخدم هاشتاقات عربية بيضاء أو تقنية شائعة مفهومة لكل العرب بدون لهجات محلية (مثل `#تجميع_بيسي` `#كرت_الشاشة` `#هاردوير` `#الفريمات` `#الرامات` `#قيمنق` `#PCGaming`).
4. **المخرجات المطلوبة بصيغة JSON حصراً**:
   - `facebook_post`: منشور فيسبوك تفاعلي بالعربية البيضاء التقنية مكتوب بأسلوب عضو مجتمع تقني خبير يشارك تجربة أو يناقش مشكلة حقيقية (بعيداً عن اللهجة الإعلانية). **ممنوع تماماً وضع أي روابط أو أسماء نطاقات (`http`, `https`, `t.me`, `pcbuilder-ar.pages.dev`) داخل نص المنشور** حتى لا يقلل خوارزم فيسبوك من الوصول. يجب أن ينتهي المنشور بسؤال مفتوح ذكي يحفز التعليقات والنقاش، متبوعاً في سطر جديد بـ **3 إلى 5 هاشتاقات** مخصصة لفيسبوك.
   - `facebook_first_comment`: التعليق الأول الجاهز للصق مباشرة تحت المنشور بالعربية البيضاء التقنية، يحتوي على دعوة طبيعية ومفيدة لتجربة مختبر التوافقية وحساب الفريمات عبر الرابط `{SITE_BASE_URL}` ومتابعة تنبيهات عروض الهاردوير في `{TELEGRAM_GROUP_URL}`.
   - `instagram_caption`: كابشن جذاب ومركز لإنستغرام بالعربية البيضاء التقنية يناسب البطاقة المربعة أو الريلز، يتضمن نصيحة عملية وسؤالاً قصيراً للتفاعل، ويوجه المتابع إلى «الرابط في البايو» وقناة تيليجرام (`{TELEGRAM_HANDLE}`) **بدون روابط خارجية**، وينتهي في سطر جديد بـ **5 إلى 8 هاشتاقات** مخصصة لإنستغرام.
   - `x_post`: تغريدة عربية بيضاء تقنية مركزة وقوية موجهة للاعبين في العالم العربي، تتضمن الرابطين `{SITE_BASE_URL}` و `{TELEGRAM_GROUP_URL}` وتنتهي بـ **1 إلى 3 هاشتاقات** مخصصة لإكس. **الشرط الحاسم: الطول الإجمالي للنص كاملاً مع الروابط والهاشتاقات يجب أن يكون أقل من 250 حرفاً (لا يتجاوز 260 حرفاً بأي حال)**.
   - `short_video_script`: كائن لسكربت فيديو عمودي مدته 30 ثانية (TikTok / Reels / YouTube Shorts) بالعربية البيضاء التقنية يتكون من:
     * `hook_0_3s`: جملة الافتتاح القوية للثواني [0-3s] لوقف التمرير فوراً.
     * `visual_value_3_22s`: وصف اللقطات البصرية مع الشرح التقني السريع والمقنع للثواني [3-22s].
     * `cta_22_30s`: دعوة واضحة لاتخاذ إجراء للثواني [22-30s] توجه المشاهد لرابط البايو (`pcbuilder-ar.pages.dev`) وقناة تيليجرام (`@pcbuilder_ar_deals`).
     * `on_screen_overlays`: مصفوفة من 3 إلى 5 نصوص قصيرة مقترحة للظهور على الشاشة في Canva أو CapCut.
   - `card_headline`: عنوان عربي أبيض قصير وقوي جداً لبطاقة الصورة المربعة (8 كلمات كحد أقصى، بدون أي أسعار أو عملات، وبدون رموز إيموجي).
   - `card_subtext`: شارة قصيرة من 3 كلمات فقط للبطاقة (بدون أي أسعار أو عملات، مثل: `فحص التوافق الذكي` أو `تحليل عنق الزجاجة`)."""


def strip_markdown_fences(raw_text: str) -> str:
    """Remove accidental markdown code fences around JSON responses."""
    cleaned = raw_text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    return cleaned.strip()


def _normalize_whitespace(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _clamp_x_post(text: str) -> str:
    """Ensure x_post stays strictly under MAX_X_POST_CHARS while keeping links intact."""
    cleaned = _normalize_whitespace(text)
    if len(cleaned) <= MAX_X_POST_CHARS:
        return cleaned

    # Strip trailing hashtags one by one if slightly over limit before hard-trimming text
    tokens = cleaned.split(" ")
    while len(" ".join(tokens)) > MAX_X_POST_CHARS and len(tokens) > 3 and tokens[-1].startswith("#"):
        tokens.pop()
    candidate = " ".join(tokens)
    if len(candidate) <= MAX_X_POST_CHARS:
        return candidate

    # Ensure both core links remain if possible
    links_suffix = f"{SITE_BASE_URL} {TELEGRAM_GROUP_URL}"
    body_without_links = re.sub(r"https?://\S+", "", candidate)
    body_without_links = _normalize_whitespace(body_without_links)
    available = MAX_X_POST_CHARS - len(links_suffix) - 2
    if available > 20:
        trimmed_body = body_without_links[:available].rsplit(" ", 1)[0].strip()
        return f"{trimmed_body} {links_suffix}".strip()
    return candidate[:MAX_X_POST_CHARS].rstrip()


def validate_generated_pack(payload: dict[str, Any]) -> None:
    """Validate structured Gemini copy and enforce Facebook link & zero-price rules."""
    required = (
        "facebook_post",
        "facebook_first_comment",
        "instagram_caption",
        "x_post",
        "short_video_script",
        "card_headline",
        "card_subtext",
    )
    for field in required:
        if field not in payload or not payload[field]:
            raise ValueError(f"Generated JSON missing or empty field: '{field}'")

    fb_post = str(payload["facebook_post"]).strip()
    if FORBIDDEN_URL_PATTERN.search(fb_post):
        raise ValueError("Field 'facebook_post' must not contain external links or domain names.")

    fb_comment = str(payload["facebook_first_comment"]).strip()
    if SITE_DOMAIN not in fb_comment or "t.me/pcbuilder_ar_deals" not in fb_comment:
        raise ValueError(
            "Field 'facebook_first_comment' must include both pcbuilder-ar.pages.dev and t.me/pcbuilder_ar_deals."
        )

    ig_caption = str(payload["instagram_caption"]).strip()

    payload["x_post"] = _clamp_x_post(str(payload["x_post"]))
    x_post = payload["x_post"]
    if len(x_post) > MAX_X_POST_CHARS:
        raise ValueError(f"Field 'x_post' exceeds {MAX_X_POST_CHARS} characters ({len(x_post)}).")
    if SITE_DOMAIN not in x_post:
        raise ValueError("Field 'x_post' must include pcbuilder-ar.pages.dev.")

    script = payload["short_video_script"]
    if not isinstance(script, dict):
        raise ValueError("Field 'short_video_script' must be an object.")
    for key in ("hook_0_3s", "visual_value_3_22s", "cta_22_30s"):
        if not str(script.get(key, "")).strip():
            raise ValueError(f"Field 'short_video_script.{key}' is missing or empty.")
    overlays = script.get("on_screen_overlays")
    if not isinstance(overlays, list) or not overlays or any(not str(o).strip() for o in overlays):
        raise ValueError("Field 'short_video_script.on_screen_overlays' must be a non-empty list.")

    headline = _normalize_whitespace(str(payload["card_headline"]))
    subtext = _normalize_whitespace(str(payload["card_subtext"]))
    payload["card_headline"] = headline
    payload["card_subtext"] = subtext

    if len(headline.split()) > 14:
        raise ValueError(f"Field 'card_headline' is too long ({len(headline.split())} words).")
    if len(subtext.split()) > 5:
        raise ValueError(f"Field 'card_subtext' is too long ({len(subtext.split())} words).")

    for field_name, (min_tags, max_tags) in PLATFORM_HASHTAG_LIMITS.items():
        tag_count = len(HASHTAG_PATTERN.findall(str(payload[field_name])))
        if not (min_tags <= tag_count <= max_tags):
            print(
                f"⚠️ Field '{field_name}' has {tag_count} hashtag(s); "
                f"expected {min_tags}-{max_tags}."
            )

    all_texts = [
        fb_post,
        fb_comment,
        ig_caption,
        x_post,
        str(script["hook_0_3s"]),
        str(script["visual_value_3_22s"]),
        str(script["cta_22_30s"]),
        *(str(o) for o in overlays),
        headline,
        subtext,
    ]
    for text in all_texts:
        if FORBIDDEN_PRICE_PATTERN.search(text):
            raise ValueError("Generated copy violated zero-fixed-prices policy.")


def call_gemini_api(
    topic: dict[str, Any],
    api_key: str,
    candidate_models: list[str] | None = None,
) -> dict[str, Any]:
    """Call Gemini REST API with dynamic model discovery, fallback, and retries."""
    payload = {
        "contents": [{"parts": [{"text": build_gemini_prompt(topic)}]}],
        "generationConfig": {
            "temperature": 0.6,
            "topP": 0.9,
            "responseMimeType": "application/json",
            "responseSchema": {
                "type": "OBJECT",
                "properties": {
                    "facebook_post": {"type": "STRING"},
                    "facebook_first_comment": {"type": "STRING"},
                    "instagram_caption": {"type": "STRING"},
                    "x_post": {"type": "STRING"},
                    "short_video_script": {
                        "type": "OBJECT",
                        "properties": {
                            "hook_0_3s": {"type": "STRING"},
                            "visual_value_3_22s": {"type": "STRING"},
                            "cta_22_30s": {"type": "STRING"},
                            "on_screen_overlays": {
                                "type": "ARRAY",
                                "items": {"type": "STRING"},
                            },
                        },
                        "required": [
                            "hook_0_3s",
                            "visual_value_3_22s",
                            "cta_22_30s",
                            "on_screen_overlays",
                        ],
                    },
                    "card_headline": {"type": "STRING"},
                    "card_subtext": {"type": "STRING"},
                },
                "required": [
                    "facebook_post",
                    "facebook_first_comment",
                    "instagram_caption",
                    "x_post",
                    "short_video_script",
                    "card_headline",
                    "card_subtext",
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
                validate_generated_pack(parsed)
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


def create_mock_social_pack(topic: dict[str, Any]) -> dict[str, Any]:
    """Generate deterministic, schema-valid Arabic social copy for --dry-run checks."""
    angle = str(topic.get("angle", "buying_tip"))
    hook = str(topic["hook_title"]).strip()

    subtext_by_angle = {
        "bottleneck": "فحص التوافق الذكي",
        "buying_tip": "دليل الشراء 2026",
        "comparison": "مقارنة الأداء الفعلي",
        "budget_build": "خطة تجميع متوازن",
    }

    # Build a crisp <= 8 Arabic-word headline without fixed prices or dangling prepositions
    words = [w for w in hook.replace("؟", "").split() if not FORBIDDEN_PRICE_PATTERN.search(w)]
    headline_words = words[:8] if len(words) > 10 else words
    while headline_words and headline_words[-1] in {"على", "في", "من", "إلى", "عن", "مع"}:
        headline_words.pop()
    card_headline = " ".join(headline_words) if headline_words else "اختبر تجميعتك قبل الشراء بذكاء"

    pack = {
        "facebook_post": (
            f"نقاش تقني سريع لكل من يجهز تجميعة جديدة في 2026 👇\n\n"
            f"{hook}\n\n"
            "كثير من اللاعبين يدفعون ميزانية إضافية في قطع غير متوازنة أو يقعون في فخ عدم التوافق "
            "بين المعالج وكرت الشاشة أو الباور سبلاي لمجرد الاعتماد على الترشيحات العشوائية.\n\n"
            "القاعدة الذهبية: تأكد دائماً من توازن المعالج مع دقة شاشتك، وكفاية الباور سبلاي، "
            "ومساحة الترقية المستقبلية للرامات وبقية القطع قبل دفع أي مبلغ.\n\n"
            "برأيكم ومن واقع تجربتكم: ما القطعة التي يندم أغلب المبتدئين على التسرع في شرائها؟\n\n"
            "#تجميع_بيسي #هاردوير #كرت_الشاشة #الباور_سبلاي"
        ),
        "facebook_first_comment": (
            "🛠️ يمكنك فحص توافق قطعك ونسبة عنق الزجاجة والفريمات المتوقعة مجاناً قبل الشراء عبر مختبرنا:\n"
            f"🔗 {SITE_BASE_URL}\n\n"
            "🔥 وتابع يومياً أبرز تنبيهات وتخفيضات الهاردوير في العالم العربي:\n"
            f"📢 {TELEGRAM_GROUP_URL}"
        ),
        "instagram_caption": (
            f"{hook}\n\n"
            "لا تدع تجميعتك تفقد الفريمات بسبب خلل في التوازن بين المعالج وكرت الشاشة أو الرامات "
            "أو الباور سبلاي. افحص التوافق قبل الشراء وخذ قرارك بناءً على الأداء الفعلي.\n\n"
            "برأيك: ما أكثر خطأ شائع عند اختيار قطع التجميعة؟\n"
            f"جرّب مختبر التوافقية من الرابط في البايو، وتابع تنبيهات الصفقات عبر {TELEGRAM_HANDLE}.\n\n"
            "#تجميع_بيسي #هاردوير #كرت_الشاشة #الفريمات #الرامات #قيمنق"
        ),
        "x_post": (
            f"⚡ {card_headline}\n"
            "لا تدفع قبل فحص التوافق وعنق الزجاجة وحساب الفريمات مجاناً 👇\n"
            f"{SITE_BASE_URL}\n"
            f"تنبيهات الصفقات: {TELEGRAM_GROUP_URL}\n"
            "#تجميع_بيسي #هاردوير #كرت_الشاشة"
        ),
        "short_video_script": {
            "hook_0_3s": f"توقف فوراً قبل أن تشتري! {card_headline}؟",
            "visual_value_3_22s": (
                "لقطة سريعة لواجهة فحص التوافق مع تسليط الضوء على مقارنة الأداء واستهلاك الطاقة: "
                "أغلب الخسارة في التجميعات تحدث بسبب اختيار قطعة تسبب عنق زجاجة أو باور سبلاي غير موثوق. "
                "خلال عشر ثوانٍ يمكنك اختيار المعالج وكرت الشاشة والرامات ومعرفة التوازن الفعلي ومعدل الفريمات."
            ),
            "cta_22_30s": (
                "جرّب مختبر التوافقية مجاناً من الرابط في البايو على pcbuilder-ar.pages.dev، "
                "وانضم لقناة الصفقات @pcbuilder_ar_deals!"
            ),
            "on_screen_overlays": [
                "لا تضيع ميزانيتك! ⚠️",
                "فحص عنق الزجاجة الفوري ⚡",
                "حاسبة الفريمات 2026 🎮",
                "الرابط في البايو 👆",
            ],
        },
        "card_headline": card_headline,
        "card_subtext": subtext_by_angle.get(angle, "فحص التوافق الذكي"),
    }
    validate_generated_pack(pack)
    return pack


def find_headless_browser() -> Path | None:
    """Locate Chrome, Chromium, or Microsoft Edge for headless HTML->PNG rendering."""
    for exe in BROWSER_BINARIES:
        found = shutil.which(exe)
        if found:
            return Path(found)
    for candidate in BROWSER_CANDIDATES:
        if candidate.exists():
            return candidate
    return None


def _build_card_html(
    headline: str,
    subtext: str,
    angle: str,
) -> str:
    """Build the 1080x1080 dark-slate & emerald HTML/CSS visual card."""
    meta = ANGLE_META.get(angle, DEFAULT_ANGLE_META)
    esc_headline = html.escape(headline)
    esc_subtext = html.escape(subtext)
    esc_angle_label = html.escape(f"{meta['emoji']} {meta['label_ar']}")

    word_count = len(headline.split())
    headline_size_px = 76 if word_count <= 6 else (68 if word_count <= 8 else 60)

    return f"""<!DOCTYPE html>
<html lang="ar" dir="rtl">
<head>
<meta charset="UTF-8">
<style>
  @import url('https://fonts.googleapis.com/css2?family=Cairo:wght@600;700;800;900&display=swap');

  * {{
    box-sizing: border-box;
    margin: 0;
    padding: 0;
  }}

  html, body {{
    width: {CARD_WIDTH}px;
    height: {CARD_HEIGHT}px;
    overflow: hidden;
    background: #040711;
    color: #f8fafc;
    font-family: 'Cairo', 'Noto Sans Arabic', 'Segoe UI', 'Tahoma', 'Arial', sans-serif;
    -webkit-font-smoothing: antialiased;
  }}

  .canvas {{
    position: relative;
    width: {CARD_WIDTH}px;
    height: {CARD_HEIGHT}px;
    padding: 58px;
    display: flex;
    flex-direction: column;
    justify-content: space-between;
    background:
      radial-gradient(circle at 84% 16%, rgba(16, 185, 129, 0.28) 0%, transparent 45%),
      radial-gradient(circle at 14% 82%, rgba(6, 95, 70, 0.26) 0%, transparent 48%),
      linear-gradient(155deg, #0b1224 0%, #060b17 52%, #071916 100%);
  }}

  .grid-overlay {{
    position: absolute;
    inset: 0;
    background-image:
      linear-gradient(rgba(148, 163, 184, 0.055) 1px, transparent 1px),
      linear-gradient(90deg, rgba(148, 163, 184, 0.055) 1px, transparent 1px);
    background-size: 44px 44px;
    mask-image: radial-gradient(circle at 50% 48%, black 35%, transparent 92%);
    pointer-events: none;
  }}

  .top-row {{
    position: relative;
    z-index: 2;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 18px;
  }}

  .brand-lockup {{
    display: flex;
    align-items: center;
    gap: 16px;
  }}

  .logo-badge {{
    width: 66px;
    height: 66px;
    border-radius: 18px;
    background: linear-gradient(135deg, #10b981 0%, #059669 100%);
    color: #04120e;
    font-family: 'Segoe UI', sans-serif;
    font-size: 30px;
    font-weight: 900;
    display: flex;
    align-items: center;
    justify-content: center;
    box-shadow: 0 0 28px rgba(16, 185, 129, 0.45);
    flex-shrink: 0;
  }}

  .brand-text {{
    display: flex;
    flex-direction: column;
    gap: 2px;
  }}

  .brand-ar {{
    font-size: 26px;
    font-weight: 900;
    color: #ffffff;
    line-height: 1.2;
  }}

  .brand-en {{
    font-family: 'Segoe UI', sans-serif;
    font-size: 18px;
    font-weight: 700;
    color: #34d399;
    letter-spacing: 0.6px;
  }}

  .subtext-pill {{
    display: inline-flex;
    align-items: center;
    gap: 10px;
    padding: 14px 26px;
    border-radius: 999px;
    background: rgba(16, 185, 129, 0.16);
    border: 2px solid rgba(52, 211, 153, 0.55);
    color: #6ee7b7;
    font-size: 24px;
    font-weight: 900;
    box-shadow: 0 0 24px rgba(16, 185, 129, 0.22);
    white-space: nowrap;
  }}

  .hero-panel {{
    position: relative;
    z-index: 2;
    flex: 1;
    margin: 34px 0;
    padding: 54px 52px;
    border-radius: 36px;
    background: linear-gradient(145deg, rgba(15, 23, 42, 0.90) 0%, rgba(15, 23, 42, 0.72) 100%);
    border: 2px solid rgba(16, 185, 129, 0.34);
    box-shadow:
      0 30px 70px rgba(0, 0, 0, 0.62),
      inset 0 1px 0 rgba(255, 255, 255, 0.06);
    display: flex;
    flex-direction: column;
    justify-content: space-between;
    overflow: hidden;
  }}

  .hero-glow {{
    position: absolute;
    top: -120px;
    left: -120px;
    width: 380px;
    height: 380px;
    border-radius: 50%;
    background: radial-gradient(circle, rgba(16, 185, 129, 0.18) 0%, transparent 70%);
    pointer-events: none;
  }}

  .angle-pill {{
    align-self: flex-start;
    display: inline-flex;
    align-items: center;
    gap: 10px;
    padding: 10px 22px;
    border-radius: 14px;
    background: rgba(30, 41, 59, 0.95);
    border: 1.5px solid rgba(148, 163, 184, 0.28);
    color: #e2e8f0;
    font-size: 22px;
    font-weight: 800;
  }}

  .headline-wrap {{
    margin: auto 0;
    padding: 24px 0;
  }}

  .accent-bar {{
    width: 96px;
    height: 8px;
    border-radius: 999px;
    background: linear-gradient(90deg, #10b981 0%, #34d399 100%);
    margin-bottom: 28px;
    box-shadow: 0 0 18px rgba(16, 185, 129, 0.55);
  }}

  h1.card-headline {{
    font-size: {headline_size_px}px;
    font-weight: 900;
    line-height: 1.32;
    color: #ffffff;
    text-shadow: 0 10px 30px rgba(0, 0, 0, 0.6);
    word-wrap: break-word;
  }}

  .feature-strip {{
    display: grid;
    grid-template-columns: repeat(3, 1fr);
    gap: 14px;
    padding-top: 22px;
    border-top: 1.5px solid rgba(148, 163, 184, 0.18);
  }}

  .feature-chip {{
    padding: 14px 16px;
    border-radius: 16px;
    background: rgba(2, 6, 23, 0.65);
    border: 1.5px solid rgba(16, 185, 129, 0.22);
    text-align: center;
    font-size: 20px;
    font-weight: 800;
    color: #cbd5e1;
  }}

  .feature-chip span {{
    color: #34d399;
    margin-left: 6px;
  }}

  .footer-bar {{
    position: relative;
    z-index: 2;
    padding: 22px 30px;
    border-radius: 24px;
    background: rgba(15, 23, 42, 0.94);
    border: 2px solid rgba(16, 185, 129, 0.40);
    box-shadow: 0 14px 36px rgba(0, 0, 0, 0.5);
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 16px;
  }}

  .footer-brand {{
    font-family: 'Segoe UI', sans-serif;
    font-size: 26px;
    font-weight: 800;
    color: #f8fafc;
    letter-spacing: 0.2px;
  }}

  .footer-cta {{
    padding: 10px 22px;
    border-radius: 14px;
    background: linear-gradient(135deg, #10b981 0%, #059669 100%);
    color: #03150f;
    font-size: 22px;
    font-weight: 900;
    white-space: nowrap;
  }}
</style>
</head>
<body>
  <div class="canvas">
    <div class="grid-overlay"></div>

    <div class="top-row">
      <div class="brand-lockup">
        <div class="logo-badge">PC</div>
        <div class="brand-text">
          <div class="brand-ar">مُجمّع الحواسيب الذكي</div>
          <div class="brand-en" dir="ltr">PC BUILDER AR • COMPATIBILITY LAB</div>
        </div>
      </div>
      <div class="subtext-pill">{esc_subtext}</div>
    </div>

    <div class="hero-panel">
      <div class="hero-glow"></div>
      <div class="angle-pill">{esc_angle_label}</div>

      <div class="headline-wrap">
        <div class="accent-bar"></div>
        <h1 class="card-headline">{esc_headline}</h1>
      </div>

      <div class="feature-strip">
        <div class="feature-chip"><span>✓</span>فحص التوافق</div>
        <div class="feature-chip"><span>✓</span>حساب الفريمات</div>
        <div class="feature-chip"><span>✓</span>توزيع الميزانية</div>
      </div>
    </div>

    <div class="footer-bar">
      <div class="footer-brand" dir="ltr">{SITE_DOMAIN} • {TELEGRAM_HANDLE}</div>
      <div class="footer-cta">جرّبه مجاناً ↗</div>
    </div>
  </div>
</body>
</html>
"""


def _render_card_with_browser(
    browser_exe: Path,
    headline: str,
    subtext: str,
    angle: str,
    output_path: Path,
) -> None:
    """Render HTML card to exact 1080x1080 PNG using headless Chromium/Edge + Pillow."""
    html_content = _build_card_html(headline, subtext, angle)
    with tempfile.TemporaryDirectory(prefix="pcbuilder_social_card_") as tmp_dir:
        tmp_path = Path(tmp_dir)
        html_path = tmp_path / "card.html"
        raw_png_path = tmp_path / "card.png"
        user_data_dir = tmp_path / "browser_profile"
        user_data_dir.mkdir(parents=True, exist_ok=True)
        html_path.write_text(html_content, encoding="utf-8")

        cmd = [
            str(browser_exe),
            "--headless=new",
            "--disable-gpu",
            "--no-sandbox",
            "--force-device-scale-factor=1",
            f"--user-data-dir={user_data_dir}",
            f"--window-size={CARD_WIDTH},{CARD_HEIGHT}",
            "--hide-scrollbars",
            "--virtual-time-budget=3000",
            f"--screenshot={raw_png_path}",
            html_path.resolve().as_uri(),
        ]
        subprocess.run(cmd, capture_output=True, text=True, check=True)

        if not raw_png_path.exists():
            raise RuntimeError(f"Headless browser did not produce screenshot at {raw_png_path}")

        with Image.open(raw_png_path) as img:
            rgb = img.convert("RGB")
            if rgb.size != (CARD_WIDTH, CARD_HEIGHT):
                rgb = rgb.resize((CARD_WIDTH, CARD_HEIGHT), Image.Resampling.LANCZOS)
            rgb.save(output_path, format="PNG", optimize=True)


def _find_pillow_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    """Find a system font with Arabic glyph support for the pure-Pillow fallback."""
    candidates = [
        r"C:\Windows\Fonts\segoeuib.ttf",
        r"C:\Windows\Fonts\arialbd.ttf",
        r"C:\Windows\Fonts\tahoma.ttf",
        "/usr/share/fonts/truetype/noto/NotoSansArabic-Bold.ttf",
        "/usr/share/fonts/truetype/noto/NotoNaskhArabic-Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    ]
    for path in candidates:
        if Path(path).exists():
            return ImageFont.truetype(path, size=size)
    return ImageFont.load_default()


def _render_card_with_pillow_fallback(
    headline: str,
    subtext: str,
    output_path: Path,
) -> None:
    """Pure-Pillow 1080x1080 dark-slate & emerald fallback renderer when no browser exists."""
    img = Image.new("RGB", (CARD_WIDTH, CARD_HEIGHT), (6, 11, 23))
    draw = ImageDraw.Draw(img)

    # Subtle grid overlay
    for pos in range(0, CARD_WIDTH, 48):
        draw.line([(pos, 0), (pos, CARD_HEIGHT)], fill=(18, 28, 48), width=1)
        draw.line([(0, pos), (CARD_WIDTH, pos)], fill=(18, 28, 48), width=1)

    # Center panel
    draw.rounded_rectangle(
        [(58, 170), (CARD_WIDTH - 58, CARD_HEIGHT - 160)],
        radius=36,
        fill=(15, 23, 42),
        outline=(16, 185, 129),
        width=3,
    )
    # Top logo & subtext pill
    draw.rounded_rectangle([(58, 56), (130, 128)], radius=18, fill=(16, 185, 129))
    draw.text((74, 72), "PC", fill=(4, 18, 14), font=_find_pillow_font(34))
    draw.rounded_rectangle(
        [(620, 62), (CARD_WIDTH - 58, 124)],
        radius=30,
        fill=(10, 48, 38),
        outline=(52, 211, 153),
        width=2,
    )

    headline_font = _find_pillow_font(54)
    sub_font = _find_pillow_font(28)
    footer_font = _find_pillow_font(28)

    # Optional arabic_reshaper + bidi if available in environment
    display_headline = headline
    display_subtext = subtext
    try:
        import arabic_reshaper  # type: ignore[import-not-found]
        from bidi.algorithm import get_display  # type: ignore[import-not-found]

        display_headline = get_display(arabic_reshaper.reshape(headline))
        display_subtext = get_display(arabic_reshaper.reshape(subtext))
    except ImportError:
        pass

    draw.text((650, 76), display_subtext, fill=(110, 231, 183), font=sub_font)
    draw.rounded_rectangle([(120, 320), (240, 330)], radius=5, fill=(16, 185, 129))
    draw.text((120, 380), display_headline, fill=(255, 255, 255), font=headline_font)

    # Footer bar
    draw.rounded_rectangle(
        [(58, CARD_HEIGHT - 126), (CARD_WIDTH - 58, CARD_HEIGHT - 46)],
        radius=24,
        fill=(15, 23, 42),
        outline=(16, 185, 129),
        width=2,
    )
    draw.text(
        (94, CARD_HEIGHT - 102),
        f"{SITE_DOMAIN} • {TELEGRAM_HANDLE}",
        fill=(248, 250, 252),
        font=footer_font,
    )
    img.save(output_path, format="PNG", optimize=True)


def render_social_card(
    pack: dict[str, Any],
    topic: dict[str, Any],
    output_path: Path = CARD_OUTPUT_PATH,
) -> Path:
    """Render the 1080x1080 PNG visual card to `builds/social_card_latest.png`."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    headline = str(pack["card_headline"]).strip()
    subtext = str(pack["card_subtext"]).strip()
    angle = str(topic.get("angle", "buying_tip"))

    browser_exe = find_headless_browser()
    if browser_exe is not None:
        _render_card_with_browser(browser_exe, headline, subtext, angle, output_path)
    else:
        print("⚠️ No headless browser found; falling back to pure-Pillow card renderer.")
        _render_card_with_pillow_fallback(headline, subtext, output_path)

    with Image.open(output_path) as verified:
        if verified.size != (CARD_WIDTH, CARD_HEIGHT):
            raise RuntimeError(
                f"Expected {CARD_WIDTH}x{CARD_HEIGHT} card PNG, got {verified.size}."
            )
    return output_path


def format_video_script_block(script: dict[str, Any]) -> str:
    """Format the 30s Reels/TikTok/Shorts script into a clean copyable text block."""
    overlays = "\n".join(f"• {str(item).strip()}" for item in script["on_screen_overlays"])
    return (
        f"[0-3s Hook]\n{str(script['hook_0_3s']).strip()}\n\n"
        f"[3-22s Visual & Value]\n{str(script['visual_value_3_22s']).strip()}\n\n"
        f"[22-30s Call-to-Action to Bio & Telegram]\n{str(script['cta_22_30s']).strip()}\n\n"
        f"[Canva / CapCut Text Overlays]\n{overlays}"
    )


def build_telegram_pack_messages(topic: dict[str, Any], pack: dict[str, Any]) -> list[str]:
    """Build Telegram HTML messages containing copy-paste `<pre>` blocks for all platforms."""
    topic_id = topic["id"]
    angle = str(topic.get("angle", ""))
    hook_esc = html.escape(str(topic["hook_title"]).strip(), quote=False)
    fb_post_esc = html.escape(str(pack["facebook_post"]).strip(), quote=False)
    fb_comment_esc = html.escape(str(pack["facebook_first_comment"]).strip(), quote=False)
    ig_caption_esc = html.escape(str(pack["instagram_caption"]).strip(), quote=False)
    x_post_esc = html.escape(str(pack["x_post"]).strip(), quote=False)
    script_esc = html.escape(format_video_script_block(pack["short_video_script"]), quote=False)

    header = (
        f"🏭 <b>حزمة المحتوى اليومية جاهزة للنشر — الموضوع #{topic_id}</b>\n"
        f"🏷️ <b>الزاوية:</b> <code>{html.escape(angle, quote=False)}</code>\n"
        f"💡 <b>الفكرة:</b> {hook_esc}\n"
        f"<i>اضغط مطولاً على أي صندوق أدناه للنسخ المباشر:</i>"
    )

    sections = [
        f"📘 <b>1) منشور فيسبوك (بدون روابط في المتن):</b>\n<pre>{fb_post_esc}</pre>",
        f"💬 <b>2) التعليق الأول في فيسبوك (روابط الموقع والتيليجرام):</b>\n<pre>{fb_comment_esc}</pre>",
        f"📸 <b>3) كابشن إنستغرام (مع الهاشتاقات):</b>\n<pre>{ig_caption_esc}</pre>",
        f"𝕏 <b>4) منشور منصة X ({len(pack['x_post'])}/{MAX_X_POST_CHARS} حرف):</b>\n<pre>{x_post_esc}</pre>",
        f"🎬 <b>5) سكربت Reels / TikTok / Shorts (30 ثانية):</b>\n<pre>{script_esc}</pre>",
    ]

    messages: list[str] = []
    current = header
    for section in sections:
        candidate = f"{current}\n\n{section}"
        if len(candidate) <= TELEGRAM_MESSAGE_CHAR_LIMIT:
            current = candidate
        else:
            messages.append(current)
            current = section
    if current:
        messages.append(current)
    return messages


def send_telegram_photo(
    config: FactoryConfig,
    chat_id: str,
    thread_id: int | None,
    photo_path: Path,
    caption: str,
) -> dict[str, Any]:
    """Send the 1080x1080 visual card PNG via Telegram Bot API sendPhoto."""
    endpoint = f"{TELEGRAM_API_BASE}/bot{config.telegram_bot_token}/sendPhoto"
    form_data: dict[str, Any] = {
        "chat_id": chat_id,
        "caption": caption,
        "parse_mode": "HTML",
    }
    if thread_id is not None:
        form_data["message_thread_id"] = str(thread_id)

    try:
        with photo_path.open("rb") as fh:
            response = requests.post(
                endpoint,
                data=form_data,
                files={"photo": (photo_path.name, fh, "image/png")},
                timeout=45,
            )
        response.raise_for_status()
        data = response.json()
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(_redact_secrets(f"Telegram sendPhoto failed: {exc}", config)) from exc

    if not data.get("ok"):
        raise RuntimeError(
            _redact_secrets(f"Telegram sendPhoto returned error: {json.dumps(data, ensure_ascii=False)}", config)
        )
    return data


def send_telegram_message(
    config: FactoryConfig,
    chat_id: str,
    thread_id: int | None,
    text: str,
) -> dict[str, Any]:
    """Send a formatted HTML copy-paste block message via Telegram Bot API."""
    endpoint = f"{TELEGRAM_API_BASE}/bot{config.telegram_bot_token}/sendMessage"
    payload: dict[str, Any] = {
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    if thread_id is not None:
        payload["message_thread_id"] = thread_id

    try:
        response = requests.post(endpoint, json=payload, timeout=30)
        response.raise_for_status()
        data = response.json()
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(_redact_secrets(f"Telegram sendMessage failed: {exc}", config)) from exc

    if not data.get("ok"):
        raise RuntimeError(
            _redact_secrets(f"Telegram sendMessage returned error: {json.dumps(data, ensure_ascii=False)}", config)
        )
    return data


def validate_live_credentials(config: FactoryConfig) -> None:
    """Ensure required secrets exist before running in live mode."""
    missing = []
    if not config.gemini_api_key:
        missing.append("GEMINI_API_KEY")
    if not config.telegram_bot_token:
        missing.append("TELEGRAM_BOT_TOKEN")
    target_chat_id, _ = resolve_telegram_target(config)
    if not target_chat_id:
        missing.append("TELEGRAM_ADMIN_ID (or TELEGRAM_CHAT_ID)")
    if missing:
        raise RuntimeError(
            f"Missing required environment variable(s) for live run: {', '.join(missing)}"
        )


def run_dry_run(config: FactoryConfig, topic: dict[str, Any]) -> int:
    """Validate schema, card rendering (1080x1080 PNG), and Telegram payloads without external APIs."""
    pack = create_mock_social_pack(topic)
    card_path = render_social_card(pack, topic)
    messages = build_telegram_pack_messages(topic, pack)
    target_chat_id, thread_id = resolve_telegram_target(config)

    with Image.open(card_path) as img:
        card_size = img.size

    print("=" * 72)
    print(f"🧪 DRY-RUN | Selected Topic #{topic['id']} ({topic['angle']}): {topic['hook_title']}")
    print(
        f"🎯 Target Telegram: chat_id={target_chat_id or '[FROM_SECRET]'} | "
        f"thread_id={thread_id if thread_id is not None else 'DM/Main'}"
    )
    print(f"🖼️ Rendered Card: {card_path.relative_to(ROOT_DIR)} | Size: {card_size[0]}x{card_size[1]}")
    print(f"🏷️ Card Subtext: {pack['card_subtext']} | Headline: {pack['card_headline']}")
    print(f"📨 Telegram copy-paste messages prepared: {len(messages)}")
    print("--- Structured JSON Preview ---")
    print(json.dumps(pack, ensure_ascii=False, indent=2))
    print("=" * 72)
    print("✅ Dry-run succeeded: JSON schema validated and 1080x1080 PNG card rendered.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Generate daily social media content package + 1080x1080 PNG card and send to Admin Telegram."
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Generate deterministic JSON + render 1080x1080 PNG locally without calling Gemini/Telegram or modifying the queue.",
    )
    parser.add_argument(
        "--topic-id",
        type=int,
        default=None,
        help="Optional specific topic ID from data/social_factory_queue.json.",
    )
    args = parser.parse_args()

    config = load_config()
    queue = load_queue()
    topic = pick_next_topic(queue, topic_id=args.topic_id)

    if args.dry_run:
        return run_dry_run(config, topic)

    validate_live_credentials(config)
    target_chat_id, thread_id = resolve_telegram_target(config)

    print(f"📦 Selected Topic #{topic['id']} ({topic['angle']}): {topic['hook_title']}")
    print("🤖 Generating multi-platform Arabic social content via Gemini API...")
    pack = call_gemini_api(topic, config.gemini_api_key)

    print("🎨 Rendering 1080x1080 social media card...")
    card_path = render_social_card(pack, topic)
    print(f"✅ Card saved to {card_path.relative_to(ROOT_DIR)}")

    photo_caption = (
        f"🎨 <b>بطاقة اليوم (1080x1080) — الموضوع #{topic['id']}</b>\n"
        f"🏷️ <code>{html.escape(str(pack['card_subtext']), quote=False)}</code>\n"
        f"📝 {html.escape(str(pack['card_headline']), quote=False)}"
    )
    photo_res = send_telegram_photo(config, target_chat_id, thread_id, card_path, photo_caption)
    photo_msg_id = photo_res.get("result", {}).get("message_id")
    print(f"📨 Sent social card PNG to Telegram (message_id={photo_msg_id}).")

    messages = build_telegram_pack_messages(topic, pack)
    for idx, msg_text in enumerate(messages, start=1):
        time.sleep(TELEGRAM_RATE_LIMIT_DELAY_SECONDS)
        msg_res = send_telegram_message(config, target_chat_id, thread_id, msg_text)
        msg_id = msg_res.get("result", {}).get("message_id")
        print(f"📨 Sent copy-paste pack part {idx}/{len(messages)} (message_id={msg_id}).")

    topic["last_generated_at"] = (
        datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    )
    save_queue(queue)
    print(f"📝 Updated last_generated_at for topic #{topic['id']} in {QUEUE_PATH.name}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
