from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from typing import Any

from openai import OpenAI

SHOPEE_WORD_RE = re.compile(r"\bshopee\w*\b", flags=re.IGNORECASE)
SHOPEE_HASHTAG_RE = re.compile(r"#\s*shopee\w*", flags=re.IGNORECASE)
CODE_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", flags=re.IGNORECASE)


@dataclass(frozen=True)
class CopyResult:
    threads_post: str
    threads_reply: str
    tiktok_caption: str
    tiktok_overlay: str

    def to_dict(self) -> dict[str, str]:
        return asdict(self)


def format_idr(price_raw: str | int | float) -> str:
    """Format numeric price cleanly for Indonesian copy (e.g. 49000 -> 49.000)."""
    text = str(price_raw).strip()
    digits = re.sub(r"[^\d.]", "", text)
    if not digits:
        return text
    try:
        val = int(round(float(digits)))
        return f"{val:,}".replace(",", ".")
    except ValueError:
        return text


def _strip_shopee_from_tiktok(text: str) -> str:
    cleaned = SHOPEE_HASHTAG_RE.sub("", text)
    cleaned = SHOPEE_WORD_RE.sub("link bio", cleaned)
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip()
    return cleaned


def sanitize_copy(
    raw: dict[str, Any],
    *,
    bio_number: int,
    threads_link: str,
    product_name: str,
    price_min: str,
) -> CopyResult:
    """Validate and enforce platform rules on LLM-generated copy."""
    threads_post = str(raw.get("threads_post") or "").strip()
    threads_reply = str(raw.get("threads_reply") or "").strip()
    tiktok_caption = str(raw.get("tiktok_caption") or "").strip()
    tiktok_overlay = str(raw.get("tiktok_overlay") or "").strip()

    price_fmt = format_idr(price_min)
    short_name = product_name.strip()[:60]

    if not threads_post:
        threads_post = (
            f"Baru nemu {short_name} mulai Rp{price_fmt}, asli kepake banget buat harian. "
            "Yang cari versi rapi tapi tetap hemat wajib lirik sih."
        )

    if not threads_reply:
        threads_reply = f"Yang mau cek detailnya langsung di sini ya: {threads_link}"
    elif threads_link not in threads_reply:
        threads_reply = f"{threads_reply} {threads_link}".strip()

    # Strictly forbid "Shopee" in TikTok caption and overlay to avoid reach suppression
    tiktok_caption = _strip_shopee_from_tiktok(tiktok_caption)
    tiktok_overlay = _strip_shopee_from_tiktok(tiktok_overlay)

    bio_tag = f"#{bio_number}"
    if not tiktok_caption:
        tiktok_caption = (
            f"Barang kepake banget mulai Rp{price_fmt}! "
            f"Spill nomor {bio_tag} di bio ya. #racunbarang #reviewjujur #rekomendasi"
        )
    elif bio_tag not in tiktok_caption:
        tiktok_caption = f"{tiktok_caption} Spill nomor {bio_tag} di bio ya."

    if not tiktok_overlay:
        tiktok_overlay = f"Barang berguna mulai Rp{price_fmt}!"
    if len(tiktok_overlay) > 68:
        tiktok_overlay = tiktok_overlay[:65].rsplit(" ", 1)[0].rstrip(".,;:") + "..."

    return CopyResult(
        threads_post=threads_post,
        threads_reply=threads_reply,
        tiktok_caption=tiktok_caption,
        tiktok_overlay=tiktok_overlay,
    )


def build_threads_title(copy: CopyResult, max_len: int = 500) -> str:
    """Combine Threads hook + reply while respecting GeeLark's 500-char title limit."""
    combined = f"{copy.threads_post}\n\n{copy.threads_reply}".strip()
    if len(combined) <= max_len:
        return combined

    # Always preserve the reply containing the affiliate link
    reply_block = f"\n\n{copy.threads_reply.strip()}"
    if len(reply_block) >= max_len:
        return copy.threads_reply.strip()[:max_len]

    allowed_post = max_len - len(reply_block) - 3
    trimmed_post = copy.threads_post[: max(0, allowed_post)].rstrip()
    return f"{trimmed_post}...{reply_block}"


def generate_fallback_copy(
    product_name: str,
    price_min: str,
    bio_number: int,
    threads_link: str,
) -> CopyResult:
    """Deterministic Indonesian fallback copy when running offline or without LLM_API_KEY."""
    price_fmt = format_idr(price_min)
    short_name = product_name.strip()[:55]
    raw = {
        "threads_post": (
            f"Nyesel baru tau ada {short_name} semurah ini (mulai Rp{price_fmt}). "
            "Beneran bikin aktivitas jauh lebih rapi tanpa keluar budget gede."
        ),
        "threads_reply": f"Nih aku taruh link produknya di sini biar gampang cek: {threads_link}",
        "tiktok_caption": (
            f"Ketemu lagi barang berguna mulai Rp{price_fmt}, worth it banget! "
            f"Spill nomor #{bio_number} di bio ya. #racunbarang #reviewjujur #barangunik"
        ),
        "tiktok_overlay": f"Cuma Rp{price_fmt} udah serapi ini!",
    }
    return sanitize_copy(
        raw,
        bio_number=bio_number,
        threads_link=threads_link,
        product_name=product_name,
        price_min=price_min,
    )


class Copywriter:
    """OpenAI-compatible LLM Indonesian copywriter (Gemini, Groq, OpenRouter, OpenAI)."""

    def __init__(
        self,
        api_key: str,
        base_url: str = "https://generativelanguage.googleapis.com/v1beta/openai/",
        model: str = "gemini-2.5-flash",
        client: Any | None = None,
    ):
        self.api_key = api_key
        self.base_url = base_url
        self.model = model
        self._client = client

    @property
    def client(self) -> OpenAI:
        if self._client is None:
            if not self.api_key:
                raise ValueError("LLM_API_KEY is required to call the LLM copywriter.")
            self._client = OpenAI(api_key=self.api_key, base_url=self.base_url)
        return self._client

    def generate(
        self,
        product_name: str,
        price_min: str,
        bio_number: int,
        threads_link: str,
        *,
        temperature: float = 0.8,
    ) -> CopyResult:
        price_fmt = format_idr(price_min)
        system_prompt = (
            "Kamu adalah content creator Indonesia yang santai, jujur, dan relatable. "
            "Tugasmu membuat copywriting produk untuk Threads dan TikTok tanpa terdengar seperti spam iklan.\n"
            "ATURAN KETAT:\n"
            "1. Bahasa Indonesia kasual sehari-hari (pakai 'aku/gue', 'beneran', 'worth it', dll).\n"
            "2. Jangan pernah menulis kata 'Shopee' di caption atau overlay TikTok.\n"
            "3. Balas HANYA dalam format JSON valid dengan keys: "
            "threads_post, threads_reply, tiktok_caption, tiktok_overlay."
        )
        user_prompt = (
            f"Produk: {product_name}\n"
            f"Harga mulai: Rp{price_fmt}\n"
            f"Nomor link bio TikTok: #{bio_number}\n"
            f"Link affiliate Threads: {threads_link}\n\n"
            "Buatkan:\n"
            "- threads_post: 2-3 kalimat hook penasaran/review singkat (tanpa link, maks 320 karakter).\n"
            "- threads_reply: 1 kalimat santai mengarahkan ke link affiliate Threads.\n"
            f"- tiktok_caption: 1-2 kalimat singkat + CTA 'Spill nomor #{bio_number} di bio' + 3 hashtag relevan.\n"
            "- tiktok_overlay: Hook pendek 4-6 kata untuk teks di atas video."
        )

        response = self.client.chat.completions.create(
            model=self.model,
            response_format={"type": "json_object"},
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            temperature=temperature,
        )
        content = (response.choices[0].message.content or "").strip()
        content = CODE_FENCE_RE.sub("", content).strip()
        parsed = json.loads(content)
        return sanitize_copy(
            parsed,
            bio_number=bio_number,
            threads_link=threads_link,
            product_name=product_name,
            price_min=price_min,
        )
