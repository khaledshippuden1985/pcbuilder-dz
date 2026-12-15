#!/usr/bin/env python3
"""Automated Gemini-Powered Arabic SEO Blog & Sitemap Generator for PC Builder AR."""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import sys
import time
import urllib.parse
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests

ROOT_DIR = Path(__file__).resolve().parent.parent
TOPICS_PATH = ROOT_DIR / "data" / "blog_topics.json"
BLOG_HTML_PATH = ROOT_DIR / "blog.html"
SITEMAP_PATH = ROOT_DIR / "sitemap.xml"
ARTICLES_DIR = ROOT_DIR / "articles"
BUILDS_DIR = ROOT_DIR / "builds"

SITE_BASE_URL = "https://pcbuilder-ar.pages.dev"
TELEGRAM_URL = "https://t.me/pcbuilder_ar_deals"
GEMINI_API_BASE = "https://generativelanguage.googleapis.com/v1beta"
GEMINI_MODELS_URL = f"{GEMINI_API_BASE}/models"
GEMINI_MODEL = "gemini-3.5-flash"
GEMINI_ENDPOINT = f"{GEMINI_API_BASE}/models/{GEMINI_MODEL}:generateContent"
PREFERRED_FLASH_MODELS = (
    "gemini-3.5-flash",
    "gemini-3.5-flash-lite",
    "gemini-3-flash",
    "gemini-3-flash-preview",
    "gemini-flash-latest",
)
EXCLUDED_MODEL_TOKENS = ("embedding", "imagen", "veo", "tts", "audio", "vision")
FALLBACK_PRO_MODEL = "gemini-pro-latest"

AUTO_CARDS_START = "<!-- AUTO_BLOG_CARDS_START -->"
AUTO_CARDS_END = "<!-- AUTO_BLOG_CARDS_END -->"

ARABIC_MONTHS = {
    1: "يناير",
    2: "فبراير",
    3: "مارس",
    4: "أبريل",
    5: "مايو",
    6: "يونيو",
    7: "يوليو",
    8: "أغسطس",
    9: "سبتمبر",
    10: "أكتوبر",
    11: "نوفمبر",
    12: "ديسمبر",
}

CATEGORY_STYLE_MAP = {
    "مقارنات الهاردوير": {
        "emoji": "⚔️",
        "badge_cls": "bg-sky-500/10 text-sky-700 dark:text-sky-400 border-sky-500/20",
        "hero_badge_cls": "bg-sky-500/20 border-sky-400/30 text-sky-300",
    },
    "تجميعات الألعاب": {
        "emoji": "🖥️",
        "badge_cls": "bg-emerald-500/10 text-emerald-700 dark:text-emerald-400 border-emerald-500/20",
        "hero_badge_cls": "bg-emerald-500/20 border-emerald-400/30 text-emerald-300",
    },
    "دليل الشراء والتوافق": {
        "emoji": "⚖️",
        "badge_cls": "bg-amber-500/10 text-amber-700 dark:text-amber-400 border-amber-500/20",
        "hero_badge_cls": "bg-amber-500/20 border-amber-400/30 text-amber-300",
    },
    "تحسين الأداء": {
        "emoji": "⚡",
        "badge_cls": "bg-purple-500/10 text-purple-700 dark:text-purple-400 border-purple-500/20",
        "hero_badge_cls": "bg-purple-500/20 border-purple-400/30 text-purple-300",
    },
}

DEFAULT_CATEGORY_STYLE = {
    "emoji": "📚",
    "badge_cls": "bg-emerald-500/10 text-emerald-700 dark:text-emerald-400 border-emerald-500/20",
    "hero_badge_cls": "bg-emerald-500/20 border-emerald-400/30 text-emerald-300",
}


def format_arabic_date(iso_date: str) -> str:
    """Convert YYYY-MM-DD into a human-readable Arabic date string."""
    dt = datetime.strptime(iso_date, "%Y-%m-%d")
    return f"{dt.day} {ARABIC_MONTHS[dt.month]} {dt.year}"


def load_topics() -> list[dict[str, Any]]:
    """Load the ordered SEO topic queue from data/blog_topics.json."""
    if not TOPICS_PATH.exists():
        raise FileNotFoundError(f"Missing topics queue file: {TOPICS_PATH}")
    with TOPICS_PATH.open("r", encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, list):
        raise ValueError("data/blog_topics.json must contain a JSON array.")
    return data


def save_topics(topics: list[dict[str, Any]]) -> None:
    """Persist updated topic statuses cleanly with UTF-8 encoding."""
    with TOPICS_PATH.open("w", encoding="utf-8", newline="\n") as fh:
        json.dump(topics, fh, ensure_ascii=False, indent=2)
        fh.write("\n")


def pick_next_topic(topics: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Return the first unpublished topic in the queue, or None if all are published."""
    for topic in topics:
        if not topic.get("published", False):
            return topic
    return None


def build_gemini_prompt(topic: dict[str, Any]) -> str:
    """Build a strict, high-E-E-A-T Arabic SEO prompt for Gemini."""
    keywords_str = "، ".join(topic.get("target_keywords", []))
    return f"""أنت صحفي ومهندس عتاد حواسيب (PC Hardware) خبير تكتب لموقع «مُجمّع الحواسيب الذكي» (PC Builder AR) الموجه للاعبين ومُجمّعي الأجهزة في العالم العربي (السعودية، الإمارات، الجزائر، مصر، المغرب).

المطلوب كتابة مقال تقني احترافي متوافق مع معايير SEO لعام 2026 حول الموضوع التالي:
- العنوان الرئيسي: {topic['title']}
- التصنيف: {topic['category']}
- الكلمات المفتاحية المستهدفة: {keywords_str}

القواعد الصارمة التي يجب الالتزام بها 100%:
1. **ممنوع تماماً ذكر أي أسعار ثابتة أو عملات مالية** (لا تذكر الدولار $ أو الريال أو الدرهم أو الدينار أو الجنيه أو أي أرقام أسعار). موقعنا «مختبر التوافقية وحساب الفريمات» خالٍ من الأسعار الثابتة؛ بدلاً من ذلك استخدم مصطلحات الفئات: «الفئة الاقتصادية»، «الفئة المتوسطة»، «الفئة الاحترافية / العليا».
2. **الطول والجودة**: اكتب مقالاً شاملاً وعملياً يتراوح بين 1000 إلى 1400 كلمة بلغة عربية تقنية واضحة وسلسة (مع الإبقاء على مصطلحات العتاد الإنجليزية الدقيقة مثل DDR5, NVMe, VRAM, Bottleneck, DLSS, FSR).
3. **الهيكل الدلالي (Semantic HTML)** داخل الحقل `article_html`:
   - ابدأ بفقرة `<p>` تمهيدية قوية تجذب القارئ وتوضح فائدة المقال.
   - استخدم عناوين فرعية منظمة بوسوم `<h2>` و `<h3>` وفقرات `<p>` مركزة وقوائم `<ul><li>`.
   - أدرج جدول مقارنة تقني احترافي باستخدام `<table><thead><tr><th>...</th></tr></thead><tbody>...</tbody></table>`.
   - أدرج إشارات وروابط داخلية طبيعية داخل السياق نحو:
     * أداة فحص التوافقية وحساب الفريمات عبر الرابط النسبي `../index.html`
     * قناة صفقات وتنبيهات الهاردوير على تيليجرام عبر الرابط `https://t.me/pcbuilder_ar_deals`
   - اختتم المقال بقسم الأسئلة الشائعة (`<h2>الأسئلة الشائعة</h2>`) يتضمن نفس الأسئلة الثلاثة الموجودة في `faq_schema_items` وإجاباتها المختصرة الواضحة.
   - لا تضع وسم `<h1>` أو `<html>` أو `<head>` أو `<body>` داخل `article_html`.
4. **مخرجات JSON منظمة حصراً**:
   - `meta_description`: وصف SEO جذاب بين 130 و160 حرفاً.
   - `read_time_minutes`: عدد صحيح يمثل وقت القراءة بالدقائق (مثلاً 6 أو 7).
   - `excerpt`: ملخص موجز من جملتين مناسب لبطاقة المقال وصندوق الخلاصة.
   - `article_html`: محتوى المقال الكامل بصيغة HTML دلالية نظيفة.
   - `faq_schema_items`: مصفوفة تحتوي على 3 كائنات بالضبط، كل كائن فيه `question` و `answer` نصية خالية من وسوم HTML."""


class _ModelFallbackError(RuntimeError):
    """Internal signal to immediately switch to the next candidate Gemini model."""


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
    """Query v1beta/models and return prioritized generateContent-capable models."""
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
        print(f"⚠️ Failed to list Gemini models dynamically ({exc}); using default fallback list.")
        return [*PREFERRED_FLASH_MODELS, FALLBACK_PRO_MODEL]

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

    return selected


def call_gemini_api(topic: dict[str, Any], api_key: str) -> dict[str, Any]:
    """Call Gemini REST API with dynamic model selection, fallback, and retries."""
    payload = {
        "contents": [{"parts": [{"text": build_gemini_prompt(topic)}]}],
        "generationConfig": {
            "temperature": 0.65,
            "topP": 0.9,
            "responseMimeType": "application/json",
            "responseSchema": {
                "type": "OBJECT",
                "properties": {
                    "meta_description": {"type": "STRING"},
                    "read_time_minutes": {"type": "INTEGER"},
                    "excerpt": {"type": "STRING"},
                    "article_html": {"type": "STRING"},
                    "faq_schema_items": {
                        "type": "ARRAY",
                        "items": {
                            "type": "OBJECT",
                            "properties": {
                                "question": {"type": "STRING"},
                                "answer": {"type": "STRING"},
                            },
                            "required": ["question", "answer"],
                        },
                    },
                },
                "required": [
                    "meta_description",
                    "read_time_minutes",
                    "excerpt",
                    "article_html",
                    "faq_schema_items",
                ],
            },
        },
    }

    candidate_models = select_gemini_models(api_key)[:6]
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
                    timeout=120,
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
                raw_text = strip_markdown_fences(raw_text)
                parsed = json.loads(raw_text)
                validate_generated_payload(parsed)
                return parsed
            except _ModelFallbackError as exc:
                last_error = exc
                if has_fallback:
                    print(f"⚠️ {exc}. Falling back to next model...")
                break
            except Exception as exc:  # noqa: BLE001
                last_error = exc
                if attempt < 3:
                    wait_seconds = 2**attempt
                    print(
                        f"⚠️ Attempt {attempt} with '{model_name}' failed ({exc}). "
                        f"Retrying in {wait_seconds}s..."
                    )
                    time.sleep(wait_seconds)

    raise RuntimeError(
        f"Gemini API generation failed across candidate models {candidate_models}: {last_error}"
    )


def strip_markdown_fences(raw_text: str) -> str:
    """Remove accidental markdown code fences around JSON responses."""
    cleaned = raw_text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    return cleaned.strip()


def validate_generated_payload(payload: dict[str, Any]) -> None:
    """Ensure all required fields from Gemini exist and are non-empty."""
    required = [
        "meta_description",
        "read_time_minutes",
        "excerpt",
        "article_html",
        "faq_schema_items",
    ]
    for field in required:
        if field not in payload or not payload[field]:
            raise ValueError(f"Generated JSON missing or empty field: '{field}'")
    if not isinstance(payload["faq_schema_items"], list):
        raise ValueError("faq_schema_items must be a list.")


def build_mid_cta_box() -> str:
    """Return a clean, non-intrusive mid-article CTA box linking to the Compatibility & FPS Lab."""
    return """
<div class="my-8 p-5 sm:p-6 rounded-2xl bg-gradient-to-l from-emerald-600/15 via-emerald-500/10 to-sky-500/10 border border-emerald-500/30 flex flex-col md:flex-row items-start md:items-center justify-between gap-4">
  <div class="space-y-1">
    <h3 class="text-base sm:text-lg font-black text-slate-900 dark:text-white !mt-0 !mb-1">
      🛠️ اختبر توافق قطعك واحسب الفريمات (FPS) مجاناً
    </h3>
    <p class="text-xs sm:text-sm text-slate-600 dark:text-slate-300 !my-0">
      تأكد من خلو تجميعتك من عنق الزجاجة وتوافق اللوحة والرام والباور قبل الشراء عبر مختبر التوافقية الذكي.
    </p>
  </div>
  <a href="../index.html"
     class="shrink-0 w-full md:w-auto text-center inline-flex items-center justify-center gap-2 px-5 py-3 rounded-xl bg-emerald-600 hover:bg-emerald-500 text-white font-black text-xs sm:text-sm shadow-md shadow-emerald-600/20 transition whitespace-nowrap no-underline">
    <span>⚡ افتح فاحص التوافق والفريمات</span>
    <span>←</span>
  </a>
</div>
""".strip()


def inject_mid_article_cta(article_html: str) -> str:
    """Insert the mid-article CTA cleanly before the middle <h2> heading."""
    matches = list(re.finditer(r"<h2\b", article_html, flags=re.IGNORECASE))
    cta_html = build_mid_cta_box()
    if len(matches) >= 2:
        split_idx = matches[len(matches) // 2].start()
        return f"{article_html[:split_idx]}\n{cta_html}\n{article_html[split_idx:]}"
    return f"{article_html}\n{cta_html}"


def render_article_html(
    topic: dict[str, Any],
    generated: dict[str, Any],
    iso_date: str,
) -> str:
    """Render the complete standalone RTL Arabic HTML page for articles/{slug}.html."""
    slug = topic["slug"]
    title = topic["title"]
    category = topic["category"]
    keywords = topic.get("target_keywords", [])
    keywords_str = ", ".join(keywords)
    canonical_url = f"{SITE_BASE_URL}/articles/{slug}.html"
    meta_desc = str(generated["meta_description"]).strip()
    excerpt = str(generated["excerpt"]).strip()
    read_time = int(generated.get("read_time_minutes", 6))
    arabic_date = format_arabic_date(iso_date)
    style = CATEGORY_STYLE_MAP.get(category, DEFAULT_CATEGORY_STYLE)

    body_with_mid_cta = inject_mid_article_cta(str(generated["article_html"]).strip())

    article_ld = {
        "@context": "https://schema.org",
        "@type": "Article",
        "headline": title,
        "description": meta_desc,
        "keywords": keywords_str,
        "datePublished": iso_date,
        "dateModified": iso_date,
        "inLanguage": "ar",
        "author": {"@type": "Organization", "name": "مُجمّع الحواسيب الذكي"},
        "publisher": {
            "@type": "Organization",
            "name": "مُجمّع الحواسيب الذكي",
            "logo": {"@type": "ImageObject", "url": f"{SITE_BASE_URL}/og-banner.png"},
        },
        "mainEntityOfPage": canonical_url,
    }

    faq_entities = []
    for item in generated.get("faq_schema_items", []):
        q = str(item.get("question", "")).strip()
        a = str(item.get("answer", "")).strip()
        if q and a:
            faq_entities.append(
                {
                    "@type": "Question",
                    "name": q,
                    "acceptedAnswer": {"@type": "Answer", "text": a},
                }
            )

    faq_ld = {
        "@context": "https://schema.org",
        "@type": "FAQPage",
        "mainEntity": faq_entities,
    }

    esc_title = html.escape(title)
    esc_desc = html.escape(meta_desc)
    esc_keywords = html.escape(keywords_str)
    esc_excerpt = html.escape(excerpt)
    esc_category = html.escape(category)
    encoded_url = urllib.parse.quote(canonical_url, safe="")
    encoded_share_text = urllib.parse.quote(f"{title} | مُجمّع الحواسيب الذكي", safe="")

    return f"""<!DOCTYPE html>
<html lang="ar" dir="rtl">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">

  <!-- Primary SEO Meta Tags -->
  <title>{esc_title} | مُجمّع الحواسيب الذكي</title>
  <meta name="description" content="{esc_desc}">
  <meta name="keywords" content="{esc_keywords}">
  <meta name="robots" content="index, follow">
  <meta name="theme-color" content="#0f172a">
  <link rel="canonical" href="{canonical_url}">

  <!-- Embedded SVG Favicon -->
  <link rel="icon" type="image/svg+xml" href="data:image/svg+xml,<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 100 100'><rect width='100' height='100' rx='22' fill='%2310b981'/><text x='50' y='67' font-size='55' text-anchor='middle' fill='%230f172a' font-family='sans-serif' font-weight='bold'>PC</text></svg>">

  <!-- Open Graph / Social Sharing -->
  <meta property="og:type" content="article">
  <meta property="og:site_name" content="مُجمّع الحواسيب الذكي • PC Builder AR">
  <meta property="og:url" content="{canonical_url}">
  <meta property="og:title" content="{esc_title}">
  <meta property="og:description" content="{esc_desc}">
  <meta property="og:image" content="{SITE_BASE_URL}/og-banner.png?v=12">
  <meta property="article:published_time" content="{iso_date}">
  <meta name="twitter:card" content="summary_large_image">
  <meta name="twitter:title" content="{esc_title}">
  <meta name="twitter:description" content="{esc_desc}">
  <meta name="twitter:image" content="{SITE_BASE_URL}/og-banner.png?v=12">

  <!-- JSON-LD Structured Data (Article + FAQPage) -->
  <script type="application/ld+json">{json.dumps(article_ld, ensure_ascii=False)}</script>
  <script type="application/ld+json">{json.dumps(faq_ld, ensure_ascii=False)}</script>

  <script>
    if (localStorage.getItem('theme') === 'dark' || (!('theme' in localStorage) && window.matchMedia('(prefers-color-scheme: dark)').matches)) {{
      document.documentElement.classList.add('dark');
    }} else {{
      document.documentElement.classList.remove('dark');
    }}
  </script>

  <script src="https://cdn.tailwindcss.com"></script>
  <link href="https://fonts.googleapis.com/css2?family=Cairo:wght@400;600;700;800;900&display=swap" rel="stylesheet">
  <script>
    tailwind.config = {{
      darkMode: 'class',
      theme: {{
        extend: {{
          fontFamily: {{ sans: ['Cairo', 'sans-serif'] }}
        }}
      }}
    }}
  </script>
  <style>
    html, body {{
      overflow-x: hidden;
    }}
    .no-scrollbar::-webkit-scrollbar {{
      display: none;
    }}
    .no-scrollbar {{
      -ms-overflow-style: none;
      scrollbar-width: none;
    }}
    .ltr-isolate {{
      unicode-bidi: isolate;
    }}
    .article-prose h2 {{
      font-size: 1.35rem;
      font-weight: 900;
      color: #0f172a;
      margin-top: 2rem;
      margin-bottom: 0.75rem;
      padding-bottom: 0.4rem;
      border-bottom: 1px solid rgba(148, 163, 184, 0.35);
    }}
    .dark .article-prose h2 {{
      color: #ffffff;
    }}
    .article-prose h3 {{
      font-size: 1.1rem;
      font-weight: 800;
      color: #047857;
      margin-top: 1.4rem;
      margin-bottom: 0.5rem;
    }}
    .dark .article-prose h3 {{
      color: #34d399;
    }}
    .article-prose p {{
      font-size: 0.95rem;
      line-height: 1.9;
      color: #334155;
      margin-bottom: 1rem;
    }}
    .dark .article-prose p {{
      color: #cbd5e1;
    }}
    .article-prose ul, .article-prose ol {{
      list-style-type: disc;
      padding-right: 1.5rem;
      margin-bottom: 1.1rem;
      space-y: 0.5rem;
    }}
    .article-prose li {{
      font-size: 0.93rem;
      line-height: 1.8;
      color: #334155;
      margin-bottom: 0.4rem;
    }}
    .dark .article-prose li {{
      color: #cbd5e1;
    }}
    .article-prose a:not(.no-underline) {{
      color: #059669;
      font-weight: 800;
      text-decoration: underline;
      text-underline-offset: 4px;
    }}
    .dark .article-prose a:not(.no-underline) {{
      color: #34d399;
    }}
    .article-prose table {{
      width: 100%;
      border-collapse: collapse;
      margin: 1.5rem 0;
      font-size: 0.85rem;
      overflow: hidden;
      border-radius: 0.9rem;
      border: 1px solid rgba(148, 163, 184, 0.35);
    }}
    .article-prose th {{
      background-color: #e2e8f0;
      color: #0f172a;
      font-weight: 900;
      padding: 0.75rem 0.9rem;
      text-align: right;
    }}
    .dark .article-prose th {{
      background-color: #334155;
      color: #ffffff;
    }}
    .article-prose td {{
      padding: 0.75rem 0.9rem;
      border-top: 1px solid rgba(148, 163, 184, 0.25);
      color: #334155;
    }}
    .dark .article-prose td {{
      color: #e2e8f0;
    }}
    .article-prose tr:nth-child(even) td {{
      background-color: rgba(241, 245, 249, 0.65);
    }}
    .dark .article-prose tr:nth-child(even) td {{
      background-color: rgba(15, 23, 42, 0.45);
    }}
  </style>
</head>
<body class="bg-slate-200/80 dark:bg-slate-900 text-slate-800 dark:text-slate-100 min-h-screen pt-4 sm:pt-6 px-3 sm:px-4 pb-10 transition-colors duration-200">

  <div class="max-w-5xl mx-auto">

    <!-- HERO BANNER HEADER -->
    <header class="relative overflow-hidden rounded-3xl bg-gradient-to-l from-slate-900 via-slate-800 to-emerald-950 text-white p-5 sm:p-6 md:p-8 mb-6 shadow-md border border-slate-700/60">
      <div class="absolute inset-0 opacity-10 pointer-events-none" style="background-image: radial-gradient(#10b981 1px, transparent 1px); background-size: 20px 20px;"></div>

      <div class="relative z-10 flex flex-col lg:flex-row items-start lg:items-center justify-between gap-5">
        <div class="space-y-2.5 max-w-2xl">
          <div class="inline-flex flex-wrap items-center gap-2 px-3 py-1 rounded-full border text-xs font-extrabold {style['hero_badge_cls']}">
            <span>{style['emoji']} {esc_category}</span>
            <span>•</span>
            <span>⏱️ {read_time} دقائق قراءة</span>
            <span>•</span>
            <span>📅 {arabic_date}</span>
          </div>
          <h1 class="text-2xl md:text-3xl font-black tracking-tight text-white leading-snug">
            {esc_title}
          </h1>
          <p class="text-slate-300 text-xs md:text-sm leading-relaxed">
            {esc_excerpt}
          </p>
        </div>

        <!-- Header Controls -->
        <div class="flex flex-wrap items-center gap-2.5 bg-slate-950/60 backdrop-blur-md p-2.5 rounded-2xl border border-slate-700/80 shrink-0">
          <a href="{TELEGRAM_URL}" target="_blank" rel="noopener noreferrer"
             class="inline-flex items-center justify-center gap-1.5 px-3.5 py-2 rounded-xl bg-sky-500/20 hover:bg-sky-500/30 border border-sky-400/40 text-sky-300 hover:text-white text-xs font-extrabold transition shadow-xs whitespace-nowrap min-h-[40px]">
            <svg class="w-3.5 h-3.5 fill-current shrink-0" viewBox="0 0 24 24"><path d="M12 2C6.48 2 2 6.48 2 12s4.48 10 10 10 10-4.48 10-10S17.52 2 12 2zm4.64 6.8c-.15 1.58-.8 5.42-1.13 7.19-.14.75-.42 1-.68 1.03-.58.05-1.02-.38-1.58-.75-.88-.58-1.38-.94-2.23-1.5-.99-.65-.35-1.01.22-1.59.15-.15 2.71-2.48 2.76-2.69a.2.2 0 00-.05-.18c-.06-.05-.14-.03-.21-.02-.09.02-1.49.95-4.22 2.79-.4.27-.76.41-1.08.4-.36-.01-1.04-.2-1.55-.37-.63-.2-1.12-.31-1.08-.66.02-.18.27-.36.74-.55 2.92-1.27 4.86-2.11 5.83-2.51 2.78-1.16 3.35-1.36 3.73-1.36.08 0 .27.02.39.12.1.08.13.19.14.27-.01.06.01.24 0 .38z"/></svg>
            <span>قناة التيليجرام</span>
          </a>

          <a href="../index.html" class="inline-flex items-center justify-center gap-1.5 px-3.5 py-2 rounded-xl bg-emerald-600 hover:bg-emerald-500 text-white text-xs font-black transition shadow-xs whitespace-nowrap min-h-[40px]">
            <span>🛠️ مختبر التوافق والفريمات</span>
          </a>

          <button id="btn-theme-toggle" type="button" class="inline-flex items-center justify-center gap-1.5 bg-slate-800 hover:bg-slate-700 border border-slate-600 px-3.5 py-2 rounded-xl text-xs font-bold text-slate-200 transition cursor-pointer whitespace-nowrap min-h-[40px]">
            🌙 وضع داكن
          </button>
        </div>
      </div>
    </header>

    <!-- STICKY NAVIGATION BREADCRUMBS -->
    <nav class="sticky top-3 z-40 flex flex-wrap items-center justify-between gap-3 mb-6 bg-slate-100/95 dark:bg-slate-800/95 backdrop-blur-md p-2 rounded-2xl border border-slate-300/80 dark:border-slate-700 shadow-md">
      <div class="flex items-center gap-1.5 overflow-x-auto no-scrollbar">
        <a href="../index.html" class="shrink-0 whitespace-nowrap px-3.5 py-2 rounded-xl text-xs sm:text-sm font-extrabold text-slate-700 dark:text-slate-300 hover:text-emerald-600 dark:hover:text-emerald-400 transition flex items-center gap-1.5">
          <span>🏠</span>
          <span>أداة التجميع</span>
        </a>
        <span class="text-slate-400">/</span>
        <a href="../blog.html" class="shrink-0 whitespace-nowrap px-3.5 py-2 rounded-xl text-xs sm:text-sm font-extrabold text-slate-700 dark:text-slate-300 hover:text-emerald-600 dark:hover:text-emerald-400 transition flex items-center gap-1.5">
          <span>📚</span>
          <span>المدونة والدليل</span>
        </a>
        <span class="text-slate-400">/</span>
        <span class="shrink-0 whitespace-nowrap px-3.5 py-2 rounded-xl text-xs sm:text-sm font-extrabold bg-emerald-600 text-white shadow-xs">
          {esc_category}
        </span>
      </div>

      <div class="flex items-center gap-2">
        <a href="../index.html" class="px-3 py-1.5 rounded-xl text-xs font-black bg-emerald-600 hover:bg-emerald-500 text-white transition whitespace-nowrap">
          ⚡ فحص التوافقية
        </a>
      </div>
    </nav>

    <!-- MAIN ARTICLE CARD -->
    <main class="space-y-8">
      <article class="bg-white/95 dark:bg-slate-800/95 p-6 sm:p-10 rounded-3xl border border-slate-300/80 dark:border-slate-700 shadow-sm space-y-6">

        <!-- Article Meta & Quick Summary -->
        <div class="border-b border-slate-200 dark:border-slate-700 pb-5 space-y-4">
          <div class="flex flex-wrap items-center justify-between gap-3">
            <span class="inline-flex items-center gap-1.5 px-3 py-1 rounded-full text-xs font-black border {style['badge_cls']}">
              <span>{style['emoji']}</span>
              <span>{esc_category}</span>
            </span>
            <div class="flex items-center gap-2 text-xs text-slate-500 dark:text-slate-400 font-bold">
              <span>📅 {arabic_date}</span>
              <span>•</span>
              <span class="text-emerald-600 dark:text-emerald-400">فريق مُجمّع الحواسيب التقني</span>
            </div>
          </div>

          <div class="p-4 rounded-2xl bg-slate-100 dark:bg-slate-900/60 border border-slate-200 dark:border-slate-700/80 text-xs sm:text-sm text-slate-700 dark:text-slate-300 leading-relaxed font-semibold">
            📌 <strong>الخلاصة السريعة:</strong> {esc_excerpt}
          </div>
        </div>

        <!-- Article Prose Body (with Mid-Article CTA) -->
        <div class="article-prose overflow-x-auto">
          {body_with_mid_cta}
        </div>

        <!-- End-of-Article Prominent CTA Box -->
        <div class="mt-8 p-6 sm:p-8 rounded-3xl bg-gradient-to-l from-slate-900 via-slate-800 to-emerald-950 text-white border border-emerald-500/30 shadow-md flex flex-col md:flex-row items-start md:items-center justify-between gap-5">
          <div class="space-y-2 max-w-2xl">
            <span class="inline-block px-3 py-1 rounded-full bg-emerald-500/20 border border-emerald-400/30 text-emerald-300 text-xs font-extrabold">
              🛠️ مختبر التوافقية وحساب الفريمات (FPS)
            </span>
            <h3 class="text-lg sm:text-xl font-black text-white">
              هل أنت جاهز لاختبار تجميعتك وتفادي عنق الزجاجة؟
            </h3>
            <p class="text-xs sm:text-sm text-slate-300 leading-relaxed">
              جرّب الآن أداة الفحص الذكية لاختيار المعالج وكرت الشاشة واللوحة والرام ومزود الطاقة، وتعرّف على الفريمات المتوقعة في أشهر الألعاب مع روابط التحقق من التوفر في بلدك.
            </p>
          </div>
          <div class="flex flex-col sm:flex-row gap-2.5 w-full md:w-auto shrink-0">
            <a href="../index.html"
               class="inline-flex items-center justify-center gap-2 px-5 py-3 rounded-xl bg-emerald-500 hover:bg-emerald-400 text-slate-950 font-black text-xs sm:text-sm transition whitespace-nowrap">
              <span>⚡ ابدأ فحص تجميعتك</span>
              <span>←</span>
            </a>
            <a href="{TELEGRAM_URL}" target="_blank" rel="noopener noreferrer"
               class="inline-flex items-center justify-center gap-2 px-5 py-3 rounded-xl bg-sky-500/20 hover:bg-sky-500/30 border border-sky-400/40 text-sky-300 font-extrabold text-xs sm:text-sm transition whitespace-nowrap">
              <span>📢 قناة الصفقات</span>
            </a>
          </div>
        </div>

        <!-- Share Buttons Bar -->
        <div class="pt-5 border-t border-slate-200 dark:border-slate-700 flex flex-wrap items-center justify-between gap-3">
          <span class="text-xs font-extrabold text-slate-600 dark:text-slate-300">📤 شارك هذا الدليل مع أصدقائك:</span>
          <div class="flex flex-wrap items-center gap-2">
            <a href="https://wa.me/?text={encoded_share_text}%20{encoded_url}" target="_blank" rel="noopener noreferrer"
               class="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl bg-emerald-500/15 hover:bg-emerald-500/25 text-emerald-700 dark:text-emerald-300 border border-emerald-500/30 text-xs font-extrabold transition">
              <span>💬 واتساب</span>
            </a>
            <a href="https://t.me/share/url?url={encoded_url}&text={encoded_share_text}" target="_blank" rel="noopener noreferrer"
               class="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl bg-sky-500/15 hover:bg-sky-500/25 text-sky-700 dark:text-sky-300 border border-sky-500/30 text-xs font-extrabold transition">
              <span>📢 تيليجرام</span>
            </a>
            <a href="https://twitter.com/intent/tweet?url={encoded_url}&text={encoded_share_text}" target="_blank" rel="noopener noreferrer"
               class="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl bg-slate-900/10 dark:bg-slate-700/60 hover:bg-slate-900/20 dark:hover:bg-slate-700 text-slate-800 dark:text-slate-200 border border-slate-300 dark:border-slate-600 text-xs font-extrabold transition">
              <span>𝕏 مشاركة</span>
            </a>
            <button type="button" id="btn-copy-page-link"
               class="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl bg-slate-100 dark:bg-slate-700 hover:bg-slate-200 dark:hover:bg-slate-600 text-slate-800 dark:text-slate-100 border border-slate-300 dark:border-slate-600 text-xs font-extrabold transition cursor-pointer">
              <span>🔗 نسخ الرابط</span>
            </button>
          </div>
        </div>

      </article>
    </main>

    <!-- FOOTER -->
    <footer class="mt-10 space-y-6">
      <div class="bg-white/95 dark:bg-slate-800/95 backdrop-blur-md p-4 sm:p-6 lg:p-8 rounded-3xl border border-slate-300/80 dark:border-slate-700 shadow-sm space-y-6">
        <div class="grid grid-cols-1 md:grid-cols-3 gap-6 pb-6 border-b border-slate-200 dark:border-slate-700/80">
          <div class="space-y-2.5">
            <div class="flex items-center gap-2">
              <span class="w-8 h-8 rounded-xl bg-emerald-500/20 text-emerald-600 dark:text-emerald-400 font-black flex items-center justify-center text-sm">PC</span>
              <span class="font-black text-slate-900 dark:text-white text-base">مُجمّع الحواسيب الذكي</span>
            </div>
            <p class="text-xs text-slate-600 dark:text-slate-400 leading-relaxed">
              مختبر عربي ذكي متخصص في هندسة تجميعات الكمبيوتر، فحص التوافق الفيزيائي والحراري، حساب عنق الزجاجة والفريمات، وتوجيهك مباشرة لمتاجر بلدك الموثوقة.
            </p>
          </div>

          <div class="space-y-2.5">
            <h4 class="font-extrabold text-xs uppercase tracking-wider text-slate-900 dark:text-white">روابط الموقع الرئيسية</h4>
            <ul class="space-y-1.5 text-xs font-bold text-slate-600 dark:text-slate-400">
              <li><a href="../index.html" class="hover:text-emerald-600 dark:hover:text-emerald-400 transition flex items-center gap-1.5"><span>🏠</span> <span>الرئيسية (مختبر التجميع والتوافق)</span></a></li>
              <li><a href="../blog.html" class="hover:text-emerald-600 dark:hover:text-emerald-400 transition flex items-center gap-1.5"><span>📚</span> <span>المدونة والدليل التقني الشامل</span></a></li>
              <li><a href="../legal.html" class="hover:text-emerald-600 dark:hover:text-emerald-400 transition flex items-center gap-1.5"><span>⚖️</span> <span>سياسة الخصوصية وإخلاء المسؤولية</span></a></li>
              <li><a href="{TELEGRAM_URL}" target="_blank" rel="noopener noreferrer" class="hover:text-sky-500 transition flex items-center gap-1.5"><span>📢</span> <span>قناة التيليجرام (العروض والتنبيهات)</span></a></li>
            </ul>
          </div>

          <div class="space-y-2.5">
            <h4 class="font-extrabold text-xs uppercase tracking-wider text-slate-900 dark:text-white">السياسات وإخلاء المسؤولية</h4>
            <ul class="space-y-1.5 text-xs font-bold text-slate-600 dark:text-slate-400">
              <li><a href="../legal.html#affiliate" class="hover:text-emerald-600 dark:hover:text-emerald-400 transition flex items-center gap-1.5"><span>📢</span> <span>إفصاح روابط العمولة والتوجيه الجغرافي</span></a></li>
              <li><a href="../legal.html#privacy" class="hover:text-emerald-600 dark:hover:text-emerald-400 transition flex items-center gap-1.5"><span>🔒</span> <span>سياسة الخصوصية وكوكيز إعلانات Google</span></a></li>
              <li><a href="../legal.html#terms" class="hover:text-emerald-600 dark:hover:text-emerald-400 transition flex items-center gap-1.5"><span>📜</span> <span>شروط الاستخدام وإخلاء المسؤولية التقنية</span></a></li>
              <li><a href="../legal.html#contact" class="hover:text-emerald-600 dark:hover:text-emerald-400 transition flex items-center gap-1.5"><span>📬</span> <span>اتصل بنا والدعم الفني</span></a></li>
            </ul>
          </div>
        </div>

        <div class="p-4 rounded-2xl bg-slate-100 dark:bg-slate-900/80 border border-slate-200 dark:border-slate-700/80 space-y-1.5">
          <div class="flex items-center gap-2 text-xs font-black text-amber-700 dark:text-amber-400">
            <span>⚖️ إفصاح الشفافية والتسويق بالعمولة:</span>
          </div>
          <p class="text-xs text-slate-600 dark:text-slate-300 leading-relaxed font-semibold">
            مُجمّع الحواسيب الذكي أداة تقنية لفحص التوافق وحساب الفريمات ولا يعرض أسعاراً ثابتة؛ بعض الروابط قد تمنحنا عمولة بسيطة دون أي تكلفة إضافية عليك لدعم استمرارية المنصة مجاناً.
          </p>
        </div>

        <div class="flex flex-col sm:flex-row items-center justify-between gap-3 text-xs text-slate-500 dark:text-slate-400 pt-2 border-t border-slate-200/80 dark:border-slate-700/50">
          <div>
            <span>© 2026 مُجمّع الحواسيب الذكي (pcbuilder-ar.pages.dev) • جميع الحقوق محفوظة</span>
          </div>
          <div class="flex items-center gap-4">
            <a href="../index.html" class="hover:text-emerald-600 dark:hover:text-emerald-400 transition font-bold">الرئيسية</a>
            <span>•</span>
            <a href="../blog.html" class="hover:text-emerald-600 dark:hover:text-emerald-400 transition font-bold">المدونة</a>
            <span>•</span>
            <a href="../legal.html" class="hover:text-emerald-600 dark:hover:text-emerald-400 transition font-bold">الخصوصية والشروط</a>
            <span>•</span>
            <a href="{TELEGRAM_URL}" target="_blank" rel="noopener noreferrer" class="hover:text-sky-500 transition font-bold">تيليجرام</a>
          </div>
        </div>
      </div>
    </footer>

  </div>

  <script>
    // Dark Mode Toggle Logic
    const themeBtn = document.getElementById('btn-theme-toggle');
    function updateThemeBtn() {{
      if (!themeBtn) return;
      const isDark = document.documentElement.classList.contains('dark');
      themeBtn.textContent = isDark ? '☀️ وضع فاتح' : '🌙 وضع داكن';
    }}
    updateThemeBtn();
    if (themeBtn) {{
      themeBtn.addEventListener('click', () => {{
        document.documentElement.classList.toggle('dark');
        const isDark = document.documentElement.classList.contains('dark');
        localStorage.setItem('theme', isDark ? 'dark' : 'light');
        updateThemeBtn();
      }});
    }}

    // Copy Page Link Logic
    const copyBtn = document.getElementById('btn-copy-page-link');
    if (copyBtn) {{
      copyBtn.addEventListener('click', () => {{
        const url = window.location.href;
        const origHtml = copyBtn.innerHTML;
        const showDone = () => {{
          copyBtn.innerHTML = '<span>✅ تم نسخ الرابط!</span>';
          copyBtn.classList.add('bg-emerald-600', 'text-white');
          setTimeout(() => {{
            copyBtn.innerHTML = origHtml;
            copyBtn.classList.remove('bg-emerald-600', 'text-white');
          }}, 2000);
        }};
        if (navigator.clipboard && navigator.clipboard.writeText) {{
          navigator.clipboard.writeText(url).then(showDone).catch(() => showDone());
        }} else {{
          showDone();
        }}
      }});
    }}
  </script>
</body>
</html>
"""


def build_blog_card_html(
    topic: dict[str, Any],
    generated: dict[str, Any],
    iso_date: str,
) -> str:
    """Create the article card markup matching blog.html's grid card design."""
    slug = topic["slug"]
    title = html.escape(topic["title"])
    category = topic["category"]
    excerpt = html.escape(str(generated["excerpt"]).strip())
    read_time = int(generated.get("read_time_minutes", 6))
    style = CATEGORY_STYLE_MAP.get(category, DEFAULT_CATEGORY_STYLE)

    return f"""      <a href="articles/{slug}.html" data-article-slug="{slug}" class="article-card group block p-4 rounded-2xl bg-white/90 dark:bg-slate-800/90 border border-emerald-500/40 dark:border-emerald-500/30 hover:border-emerald-500/80 transition shadow-xs hover:shadow-md">
        <div class="flex items-center justify-between gap-2 mb-2">
          <span class="inline-flex items-center gap-1.5 px-2.5 py-0.5 rounded-full text-[11px] font-extrabold border {style['badge_cls']}">
            <span>{style['emoji']}</span>
            <span>{html.escape(category)}</span>
          </span>
          <span class="text-[11px] font-bold text-slate-500 dark:text-slate-400">{read_time} دقائق قراءة</span>
        </div>
        <h3 class="text-sm font-black text-slate-900 dark:text-white group-hover:text-emerald-600 dark:group-hover:text-emerald-400 transition leading-snug">
          {title}
        </h3>
        <p class="text-xs text-slate-600 dark:text-slate-400 mt-2 line-clamp-2 leading-relaxed">
          {excerpt}
        </p>
        <div class="mt-3 flex items-center justify-between text-xs font-black text-emerald-600 dark:text-emerald-400">
          <span class="flex items-center gap-1">
            <span>قراءة المقال بالكامل</span>
            <span class="transform group-hover:-translate-x-1 transition">←</span>
          </span>
          <span class="text-[10px] font-bold text-slate-400">{iso_date}</span>
        </div>
      </a>"""


def count_article_cards(blog_html: str) -> int:
    """Count total .article-card items present in blog.html."""
    return len(
        re.findall(
            r'<[a-zA-Z0-9]+\b[^>]*\bclass=["\'][^"\']*\barticle-card\b[^"\']*["\']',
            blog_html,
        )
    )


def update_blog_article_counters(blog_html: str) -> tuple[str, int]:
    """Update top/sub article counter badges in blog.html to match live .article-card count."""
    total_cards = count_article_cards(blog_html)
    updated, top_hits = re.subn(
        r"فهرس المقالات \(\d+\)",
        f"فهرس المقالات ({total_cards})",
        blog_html,
    )
    updated, sub_hits = re.subn(
        r"\d+\s+مقالات كاملة",
        f"{total_cards} مقالات كاملة",
        updated,
    )
    updated = re.sub(
        r"\d+\s+مقالات تقنية متخصصة",
        f"{total_cards} مقالات تقنية متخصصة",
        updated,
    )
    if top_hits == 0 or sub_hits == 0:
        raise ValueError(
            "Missing expected article counter badges ('فهرس المقالات (X)' / 'X مقالات كاملة') in blog.html"
        )
    return updated, total_cards


def apply_card_injection(blog_content: str, card_html: str, slug: str) -> tuple[str, int]:
    """Return updated blog.html content with the card prepended and live counters refreshed."""
    if AUTO_CARDS_START not in blog_content or AUTO_CARDS_END not in blog_content:
        raise ValueError(
            f"Missing {AUTO_CARDS_START} / {AUTO_CARDS_END} markers in {BLOG_HTML_PATH}"
        )

    start_idx = blog_content.index(AUTO_CARDS_START) + len(AUTO_CARDS_START)
    end_idx = blog_content.index(AUTO_CARDS_END)
    existing_block = blog_content[start_idx:end_idx]

    # Remove any previous card for the same slug so updates are idempotent.
    pattern = re.compile(
        rf'\s*<a href="articles/{re.escape(slug)}\.html"[\s\S]*?</a>',
        flags=re.MULTILINE,
    )
    cleaned_existing = pattern.sub("", existing_block).strip()

    if cleaned_existing:
        new_block = f"\n{card_html}\n{cleaned_existing}\n        "
    else:
        new_block = f"\n{card_html}\n        "

    with_card = blog_content[:start_idx] + new_block + blog_content[end_idx:]
    return update_blog_article_counters(with_card)


def inject_card_into_blog_html(card_html: str, slug: str) -> int:
    """Prepend a new article card into blog.html and update live article counters."""
    content = BLOG_HTML_PATH.read_text(encoding="utf-8")
    updated, total_cards = apply_card_injection(content, card_html, slug)
    BLOG_HTML_PATH.write_text(updated, encoding="utf-8", newline="\n")
    return total_cards


def load_existing_sitemap_dates() -> dict[str, str]:
    """Read existing <lastmod> dates from sitemap.xml keyed by <loc>."""
    dates: dict[str, str] = {}
    if not SITEMAP_PATH.exists():
        return dates
    try:
        root = ET.fromstring(SITEMAP_PATH.read_text(encoding="utf-8"))
        ns = {"sm": "http://www.sitemaps.org/schemas/sitemap/0.9"}
        for url_el in root.findall("sm:url", ns):
            loc_el = url_el.find("sm:loc", ns)
            lastmod_el = url_el.find("sm:lastmod", ns)
            if loc_el is not None and loc_el.text and lastmod_el is not None and lastmod_el.text:
                dates[loc_el.text.strip()] = lastmod_el.text.strip()
    except ET.ParseError:
        pass
    return dates


def regenerate_sitemap(topics: list[dict[str, Any]], today_iso: str, blog_updated: bool) -> int:
    """Regenerate valid XML sitemap.xml covering core pages, builds/*.html, and articles/*.html."""
    existing_dates = load_existing_sitemap_dates()
    topic_dates = {
        t["slug"]: t.get("published_date", today_iso)
        for t in topics
        if t.get("slug")
    }

    entries: list[tuple[str, str, str, str]] = [
        (
            f"{SITE_BASE_URL}/",
            existing_dates.get(f"{SITE_BASE_URL}/", today_iso),
            "daily",
            "1.0",
        ),
        (
            f"{SITE_BASE_URL}/blog.html",
            today_iso if blog_updated else existing_dates.get(f"{SITE_BASE_URL}/blog.html", today_iso),
            "weekly",
            "0.9",
        ),
        (
            f"{SITE_BASE_URL}/legal.html",
            existing_dates.get(f"{SITE_BASE_URL}/legal.html", "2026-11-20"),
            "monthly",
            "0.8",
        ),
    ]

    if BUILDS_DIR.exists():
        for build_file in sorted(BUILDS_DIR.glob("*.html")):
            loc = f"{SITE_BASE_URL}/builds/{build_file.name}"
            lastmod = existing_dates.get(loc, today_iso)
            entries.append((loc, lastmod, "weekly", "0.8"))

    if ARTICLES_DIR.exists():
        for article_file in sorted(ARTICLES_DIR.glob("*.html")):
            slug = article_file.stem
            loc = f"{SITE_BASE_URL}/articles/{article_file.name}"
            lastmod = topic_dates.get(slug) or existing_dates.get(loc, today_iso)
            entries.append((loc, lastmod, "weekly", "0.8"))

    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">',
    ]
    for loc, lastmod, changefreq, priority in entries:
        lines.extend(
            [
                "  <url>",
                f"    <loc>{html.escape(loc, quote=False)}</loc>",
                f"    <lastmod>{html.escape(lastmod, quote=False)}</lastmod>",
                f"    <changefreq>{html.escape(changefreq, quote=False)}</changefreq>",
                f"    <priority>{html.escape(priority, quote=False)}</priority>",
                "  </url>",
            ]
        )
    lines.append("</urlset>")
    xml_content = "\n".join(lines) + "\n"

    # Validate well-formedness before writing to disk.
    ET.fromstring(xml_content)
    SITEMAP_PATH.write_text(xml_content, encoding="utf-8", newline="\n")
    return len(entries)


def create_mock_article(topic: dict[str, Any]) -> dict[str, Any]:
    """Generate deterministic mock content for local --dry-run template verification."""
    return {
        "meta_description": f"دليل تقني شامل لعام 2026 حول {topic['title']} بدون أسعار ثابتة مع نصائح التوافقية.",
        "read_time_minutes": 6,
        "excerpt": f"نظرة تقنية متعمقة حول {topic['title']} تساعدك على اختيار القطع المتوازنة وتفادي عنق الزجاجة.",
        "article_html": f"""<p>يُعد موضوع <strong>{html.escape(topic['title'])}</strong> من أهم الركائز لأي مستخدم يخطط لبناء حاسوب ألعاب متوازن في عام 2026 عبر الفئة الاقتصادية أو المتوسطة أو الاحترافية.</p>
<h2>1. التحليل الهندسي والتوافقية</h2>
<p>قبل اختيار المكونات، تأكد من فحص التوافقية عبر <a href="../index.html">أداة فحص التوافقية وحساب الفريمات</a> وتابع التنبيهات التقنية عبر <a href="{TELEGRAM_URL}" target="_blank" rel="noopener noreferrer">قناة صفقات الهاردوير</a>.</p>
<ul>
  <li>التحقق من توافق المقبس ونوع الذاكرة العشوائية.</li>
  <li>مراعاة استقرار مزود الطاقة وتبريد المعالج.</li>
</ul>
<h2>2. جدول مقارنة الفئات</h2>
<table>
  <thead>
    <tr><th>الفئة</th><th>الدقة المستهدفة</th><th>معدل الإطارات المتوقع</th></tr>
  </thead>
  <tbody>
    <tr><td>الفئة الاقتصادية</td><td>1080p FHD</td><td>60–120 FPS</td></tr>
    <tr><td>الفئة المتوسطة</td><td>1440p QHD</td><td>90–144 FPS</td></tr>
    <tr><td>الفئة الاحترافية</td><td>4K UHD</td><td>80–120+ FPS</td></tr>
  </tbody>
</table>
<h2>الأسئلة الشائعة</h2>
<h3>هل يسبب عدم توازن المعالج وكرت الشاشة هبوطاً في الفريمات؟</h3>
<p>نعم، يؤدي التفاوت الكبير إلى عنق الزجاجة وتذبذب معدل الإطارات.</p>
<h3>كيف أتأكد من توافق القطع قبل الشراء؟</h3>
<p>استخدم مختبر التوافقية الذكي للتحقق من المقبس والرام ومزود الطاقة تلقائياً.</p>
<h3>هل تختلف متطلبات دقة 1080p عن 1440p؟</h3>
<p>نعم، تركز دقة 1080p أكثر على سرعة المعالج بينما يرتفع الحمل على كرت الشاشة في 1440p و 4K.</p>""",
        "faq_schema_items": [
            {
                "question": "هل يسبب عدم توازن المعالج وكرت الشاشة هبوطاً في الفريمات؟",
                "answer": "نعم، يؤدي التفاوت الكبير إلى عنق الزجاجة وتذبذب معدل الإطارات.",
            },
            {
                "question": "كيف أتأكد من توافق القطع قبل الشراء؟",
                "answer": "استخدم مختبر التوافقية الذكي للتحقق من المقبس والرام ومزود الطاقة تلقائياً.",
            },
            {
                "question": "هل تختلف متطلبات دقة 1080p عن 1440p؟",
                "answer": "نعم، تركز دقة 1080p أكثر على سرعة المعالج بينما يرتفع الحمل على كرت الشاشة في 1440p و 4K.",
            },
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Auto-generate Arabic SEO PC hardware articles.")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate template rendering, blog.html markers, and sitemap.xml without calling Gemini API or modifying repo files.",
    )
    args = parser.parse_args()

    today_iso = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    topics = load_topics()
    topic = pick_next_topic(topics)

    if topic is None:
        print("✅ All topics in data/blog_topics.json are already published. Nothing to do.")
        return 0

    print(f"📝 Selected topic #{topic['id']}: {topic['slug']} — {topic['title']}")

    if args.dry_run:
        generated = create_mock_article(topic)
        rendered_html = render_article_html(topic, generated, today_iso)
        card_html = build_blog_card_html(topic, generated, today_iso)

        # Verify blog.html markers, .article-card counting, and counter updates in memory
        blog_content = BLOG_HTML_PATH.read_text(encoding="utf-8")
        current_count = count_article_cards(blog_content)
        if current_count == 0:
            raise RuntimeError("No .article-card elements found in blog.html")
        simulated_blog, new_count = apply_card_injection(blog_content, card_html, topic["slug"])
        if f"فهرس المقالات ({new_count})" not in simulated_blog or f"{new_count} مقالات كاملة" not in simulated_blog:
            raise RuntimeError("Failed to update live article counters in simulated blog.html")

        # Verify JSON-LD blocks inside rendered HTML are valid JSON
        ld_matches = re.findall(
            r'<script type="application/ld\+json">(.*?)</script>',
            rendered_html,
            flags=re.DOTALL,
        )
        if len(ld_matches) != 2:
            raise RuntimeError(f"Expected 2 JSON-LD scripts, found {len(ld_matches)}")
        for block in ld_matches:
            json.loads(block)

        # Verify existing sitemap.xml is valid XML
        if SITEMAP_PATH.exists():
            ET.fromstring(SITEMAP_PATH.read_text(encoding="utf-8"))

        print(
            f"✅ Dry-run succeeded: rendered {len(rendered_html)} chars HTML & {len(card_html)} chars card; "
            f"article cards {current_count} -> {new_count}."
        )
        return 0

    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        print("❌ Error: GEMINI_API_KEY environment variable is not set.", file=sys.stderr)
        return 1

    print("🤖 Calling Gemini API to generate Arabic SEO article...")
    generated = call_gemini_api(topic, api_key)

    ARTICLES_DIR.mkdir(parents=True, exist_ok=True)
    article_path = ARTICLES_DIR / f"{topic['slug']}.html"
    article_html = render_article_html(topic, generated, today_iso)
    article_path.write_text(article_html, encoding="utf-8", newline="\n")
    print(f"📄 Wrote article page: {article_path.relative_to(ROOT_DIR)}")

    card_html = build_blog_card_html(topic, generated, today_iso)
    total_cards = inject_card_into_blog_html(card_html, topic["slug"])
    print(f"📰 Updated blog.html with new article card (total cards: {total_cards}).")

    topic["published"] = True
    topic["published_date"] = today_iso
    save_topics(topics)
    print("📋 Marked topic as published in data/blog_topics.json.")

    total_urls = regenerate_sitemap(topics, today_iso, blog_updated=True)
    print(f"🗺️ Regenerated sitemap.xml with {total_urls} valid URLs.")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
