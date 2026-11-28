from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class AccountConfig:
    account_id: str
    niche_keyword: str
    geelark_env_id: str
    bio_link_slug: str
    niche_keywords: list[str] = field(default_factory=list)
    tts_voice: str | None = None
    threads_topic: str | None = None

    @property
    def keywords(self) -> list[str]:
        kws = [k.strip() for k in self.niche_keywords if k and k.strip()]
        if self.niche_keyword and self.niche_keyword.strip() not in kws:
            kws.insert(0, self.niche_keyword.strip())
        return kws


@dataclass(frozen=True)
class Settings:
    # Shopee Affiliate API
    shopee_app_id: str
    shopee_secret: str
    shopee_endpoint: str

    # GeeLark OpenAPI
    geelark_base_url: str
    geelark_api_token: str
    geelark_app_id: str
    geelark_api_key: str

    # LLM
    llm_base_url: str
    llm_api_key: str
    llm_model: str

    # TTS & BGM
    enable_tts: bool
    tts_voice: str
    tts_rate: str
    bgm_path: Path | None

    # Media
    font_path: str | None
    ffmpeg_path: str | None
    ffprobe_path: str | None

    # Storage & scheduling
    db_path: Path
    accounts_path: Path
    work_dir: Path
    bio_export_dir: Path
    stagger_min_seconds: int
    stagger_max_seconds: int
    threads_start_delay_seconds: int
    tiktok_stagger_seconds: int
    keep_work_files: bool


def _resolve_path(raw: str, base_dir: Path) -> Path:
    p = Path(raw)
    return p if p.is_absolute() else (base_dir / p)


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return int(raw.strip())


def detect_bold_font(explicit_path: str | None = None) -> str:
    """Find a readable bold TrueType font across Windows, Linux, and macOS."""
    if explicit_path:
        p = Path(explicit_path)
        if p.exists():
            return str(p)
        raise FileNotFoundError(f"Configured FONT_PATH does not exist: {explicit_path}")

    candidates: list[str] = []
    if sys.platform == "win32":
        windir = os.environ.get("WINDIR", r"C:\Windows")
        candidates.extend(
            [
                str(Path(windir) / "Fonts" / "segoeuib.ttf"),
                str(Path(windir) / "Fonts" / "arialbd.ttf"),
                str(Path(windir) / "Fonts" / "calibrib.ttf"),
                str(Path(windir) / "Fonts" / "verdanab.ttf"),
            ]
        )
    elif sys.platform == "darwin":
        candidates.extend(
            [
                "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
                "/Library/Fonts/Arial Bold.ttf",
                "/System/Library/Fonts/Helvetica.ttc",
            ]
        )
    else:
        candidates.extend(
            [
                "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
                "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
                "/usr/share/fonts/truetype/freefont/FreeSansBold.ttf",
                "/usr/share/fonts/noto/NotoSans-Bold.ttf",
            ]
        )

    for candidate in candidates:
        if Path(candidate).exists():
            return candidate

    raise FileNotFoundError(
        "No bold TrueType font found automatically. Set FONT_PATH in .env "
        "(e.g., C:/Windows/Fonts/arialbd.ttf on Windows or "
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf on Linux)."
    )


def load_settings(env_file: str | Path | None = None, base_dir: Path | None = None) -> Settings:
    root = base_dir or PROJECT_ROOT
    dotenv_path = Path(env_file) if env_file else (root / ".env")
    if dotenv_path.exists():
        load_dotenv(dotenv_path=dotenv_path, override=False)

    bgm_raw = os.getenv("BGM_PATH", "").strip()
    bgm_path = _resolve_path(bgm_raw, root) if bgm_raw else None

    font_raw = os.getenv("FONT_PATH", "").strip() or None
    ffmpeg_raw = os.getenv("FFMPEG_PATH", "").strip() or None
    ffprobe_raw = os.getenv("FFPROBE_PATH", "").strip() or None

    return Settings(
        shopee_app_id=os.getenv("SHOPEE_APP_ID", "").strip(),
        shopee_secret=os.getenv("SHOPEE_SECRET", "").strip(),
        shopee_endpoint=os.getenv(
            "SHOPEE_ENDPOINT", "https://open-api.affiliate.shopee.co.id/graphql"
        ).strip(),
        geelark_base_url=os.getenv("GEELARK_BASE_URL", "https://openapi.geelark.com").strip().rstrip("/"),
        geelark_api_token=os.getenv("GEELARK_API_TOKEN", "").strip(),
        geelark_app_id=os.getenv("GEELARK_APP_ID", "").strip(),
        geelark_api_key=os.getenv("GEELARK_API_KEY", "").strip(),
        llm_base_url=os.getenv(
            "LLM_BASE_URL", "https://generativelanguage.googleapis.com/v1beta/openai/"
        ).strip(),
        llm_api_key=os.getenv("LLM_API_KEY", "").strip(),
        llm_model=os.getenv("LLM_MODEL", "gemini-2.5-flash").strip(),
        enable_tts=_env_bool("ENABLE_TTS", True),
        tts_voice=os.getenv("TTS_VOICE", "id-ID-GadisNeural").strip(),
        tts_rate=os.getenv("TTS_RATE", "+8%").strip(),
        bgm_path=bgm_path,
        font_path=font_raw,
        ffmpeg_path=ffmpeg_raw,
        ffprobe_path=ffprobe_raw,
        db_path=_resolve_path(os.getenv("DB_PATH", "affiliate_tracker.db").strip(), root),
        accounts_path=_resolve_path(os.getenv("ACCOUNTS_PATH", "accounts.json").strip(), root),
        work_dir=_resolve_path(os.getenv("WORK_DIR", "work").strip(), root),
        bio_export_dir=_resolve_path(os.getenv("BIO_EXPORT_DIR", "bio-site/data").strip(), root),
        stagger_min_seconds=_env_int("STAGGER_MIN_SECONDS", 30),
        stagger_max_seconds=_env_int("STAGGER_MAX_SECONDS", 90),
        threads_start_delay_seconds=_env_int("THREADS_START_DELAY_SECONDS", 60),
        tiktok_stagger_seconds=_env_int("TIKTOK_STAGGER_SECONDS", 180),
        keep_work_files=_env_bool("KEEP_WORK_FILES", False),
    )


def load_accounts(accounts_path: str | Path) -> list[AccountConfig]:
    path = Path(accounts_path)
    if not path.exists():
        raise FileNotFoundError(f"Accounts registry not found: {path}")

    raw_items: list[dict[str, Any]] = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw_items, list) or not raw_items:
        raise ValueError(f"{path} must contain a non-empty JSON array of accounts.")

    seen_ids: set[str] = set()
    accounts: list[AccountConfig] = []
    for idx, item in enumerate(raw_items, start=1):
        for req in ("account_id", "niche_keyword", "geelark_env_id", "bio_link_slug"):
            if not item.get(req):
                raise ValueError(f"Account entry #{idx} in {path} is missing required field '{req}'.")

        acc_id = str(item["account_id"]).strip()
        if acc_id in seen_ids:
            raise ValueError(f"Duplicate account_id '{acc_id}' in {path}.")
        seen_ids.add(acc_id)

        kws = item.get("niche_keywords") or []
        if not isinstance(kws, list):
            raise ValueError(f"niche_keywords for '{acc_id}' must be a list of strings.")

        accounts.append(
            AccountConfig(
                account_id=acc_id,
                niche_keyword=str(item["niche_keyword"]).strip(),
                niche_keywords=[str(k).strip() for k in kws if str(k).strip()],
                geelark_env_id=str(item["geelark_env_id"]).strip(),
                bio_link_slug=str(item["bio_link_slug"]).strip(),
                tts_voice=str(item["tts_voice"]).strip() if item.get("tts_voice") else None,
                threads_topic=str(item["threads_topic"]).strip() if item.get("threads_topic") else None,
            )
        )
    return accounts
