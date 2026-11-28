#!/usr/bin/env python3
"""
Shopee Affiliate 5-Account Automation Pipeline (Threads + TikTok via GeeLark Cloud Phones).

Usage examples:
  python pipeline.py run                      # Live run for all accounts in accounts.json
  python pipeline.py run --dry-run            # Simulate full flow (local media render, no live dispatch)
  python pipeline.py run --account acc01      # Run a single account
  python pipeline.py test-media               # Render a sample 9:16 TikTok video + Edge-TTS voiceover locally
  python pipeline.py export-bio               # Export SQLite bio-links to bio-site/data/*.json
  python pipeline.py list-phones              # List GeeLark cloud phones to get geelark_env_id values
  python pipeline.py warmup --duration 10     # Schedule TikTok warmup tasks across accounts
  python pipeline.py status                   # Show SQLite post counts and latest bio numbers
"""
from __future__ import annotations

import argparse
import json
import logging
import random
import sys
import time
from pathlib import Path
from typing import Any

import requests

# Allow running directly via `python pipeline.py` without editable install
SRC_DIR = Path(__file__).resolve().parent / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from shopee_aff.config import AccountConfig, Settings, load_accounts, load_settings
from shopee_aff.copywriter import CopyResult, Copywriter, build_threads_title, generate_fallback_copy
from shopee_aff.db import AffiliateTrackerDB
from shopee_aff.geelark import GeeLarkClient
from shopee_aff.media import generate_voiceover, get_audio_duration, make_unique_video
from shopee_aff.shopee import ShopeeAffiliateClient

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("shopee_aff")


# --- Convenience top-level wrappers matching starter script imports ---
def init_db(db_path: str | Path | None = None) -> AffiliateTrackerDB:
    settings = load_settings()
    db = AffiliateTrackerDB(db_path or settings.db_path)
    db.init_db()
    return db


def export_bio_json(account_id: str, output_file: str | Path, db_path: str | Path | None = None) -> list[dict[str, object]]:
    settings = load_settings()
    db = AffiliateTrackerDB(db_path or settings.db_path)
    db.init_db()
    return db.export_bio_json(account_id, output_file)


def download_image(image_url: str, dest_path: Path, timeout: int = 20) -> Path:
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    resp = requests.get(image_url, timeout=timeout)
    resp.raise_for_status()
    dest_path.write_bytes(resp.content)
    return dest_path


def _generate_mock_product(account: AccountConfig, bio_num: int) -> dict[str, Any]:
    item_id = f"dryrun_{account.account_id}_{bio_num:03d}"
    return {
        "itemId": item_id,
        "productName": f"{account.niche_keyword.title()} Minimalis Multifungsi Premium #{bio_num}",
        "priceMin": str(random.choice([29900, 45000, 59000, 79000, 99000])),
        "commissionRate": "0.10",
        "imageUrl": "local://sample",
        "productLink": f"https://shopee.co.id/product/1000/{bio_num}",
    }


def _create_placeholder_image(dest_path: Path, label: str) -> Path:
    from PIL import Image, ImageDraw

    dest_path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", (1080, 1080), color=(34, 42, 58))
    draw = ImageDraw.Draw(img)
    draw.rectangle([90, 90, 990, 990], fill=(240, 244, 248), outline=(255, 115, 56), width=12)
    draw.rectangle([180, 260, 900, 820], fill=(224, 231, 239))
    draw.text((220, 480), label[:36], fill=(25, 32, 46))
    img.save(dest_path, format="JPEG", quality=92)
    return dest_path


def run_for_account(
    account: AccountConfig,
    *,
    settings: Settings,
    db: AffiliateTrackerDB,
    shopee: ShopeeAffiliateClient | None,
    copywriter: Copywriter | None,
    geelark: GeeLarkClient | None,
    dry_run: bool = False,
    no_tts: bool = False,
) -> dict[str, Any] | None:
    acc_id = account.account_id
    bio_num = db.get_next_bio_number(acc_id)

    if dry_run:
        product = _generate_mock_product(account, bio_num)
        threads_link = f"https://s.shopee.co.id/dryrun-{acc_id}-th-{bio_num}"
        tiktok_link = f"https://s.shopee.co.id/dryrun-{acc_id}-tt-{bio_num}"
    else:
        assert shopee is not None
        product = shopee.fetch_fresh_product(acc_id, account.keywords, db.is_already_posted)
        if not product:
            logger.warning("[%s] No fresh products found for keywords=%s. Rotate keywords.", acc_id, account.keywords)
            return None
        origin_url = product.get("productLink") or product.get("offerLink")
        threads_link = shopee.generate_short_link(origin_url, [acc_id, "threads"])
        tiktok_link = shopee.generate_short_link(origin_url, [acc_id, "tiktok"])

    if copywriter is not None and settings.llm_api_key:
        copy_data: CopyResult = copywriter.generate(
            product_name=product["productName"],
            price_min=str(product.get("priceMin", "")),
            bio_number=bio_num,
            threads_link=threads_link,
        )
    else:
        copy_data = generate_fallback_copy(
            product_name=product["productName"],
            price_min=str(product.get("priceMin", "")),
            bio_number=bio_num,
            threads_link=threads_link,
        )

    settings.work_dir.mkdir(parents=True, exist_ok=True)
    safe_item_id = "".join(ch for ch in str(product["itemId"]) if ch.isalnum() or ch in {"_", "-"})
    img_path = settings.work_dir / f"{acc_id}_{safe_item_id}.jpg"
    vo_path = settings.work_dir / f"{acc_id}_{safe_item_id}.mp3"
    vid_path = settings.work_dir / f"{acc_id}_{safe_item_id}.mp4"

    if dry_run and product["imageUrl"] == "local://sample":
        _create_placeholder_image(img_path, product["productName"])
    else:
        download_image(product["imageUrl"], img_path)

    use_tts = settings.enable_tts and not no_tts
    voice = account.tts_voice or settings.tts_voice
    active_vo_path: Path | None = None
    if use_tts:
        vo_script = f"{copy_data.tiktok_overlay}. {copy_data.tiktok_caption}"
        try:
            active_vo_path = generate_voiceover(
                vo_script,
                vo_path,
                voice=voice,
                rate=settings.tts_rate,
            )
        except Exception as exc:
            logger.warning("[%s] Edge-TTS failed (%s); falling back to silent/BGM video.", acc_id, exc)
            active_vo_path = None

    make_unique_video(
        input_image_path=img_path,
        output_mp4=vid_path,
        overlay_text=copy_data.tiktok_overlay,
        voiceover_path=active_vo_path,
        bgm_path=settings.bgm_path,
        font_path=settings.font_path,
        ffmpeg_bin=settings.ffmpeg_path,
        ffprobe_bin=settings.ffprobe_path,
    )

    threads_title = build_threads_title(copy_data, max_len=500)
    schedule_threads = int(time.time()) + settings.threads_start_delay_seconds
    schedule_tiktok = schedule_threads + settings.tiktok_stagger_seconds

    threads_task_id = ""
    tiktok_task_ids: list[str] = []

    if dry_run:
        logger.info(
            "[%s] DRY-RUN ready (#%d): video=%s | threads_len=%d | overlay=%r",
            acc_id,
            bio_num,
            vid_path,
            len(threads_title),
            copy_data.tiktok_overlay,
        )
    else:
        assert geelark is not None
        img_resource_url = geelark.upload_temp_file(img_path)
        vid_resource_url = geelark.upload_temp_file(vid_path)

        threads_task_id = geelark.publish_threads_image(
            env_id=account.geelark_env_id,
            title=threads_title,
            images=[img_resource_url],
            schedule_at=schedule_threads,
            name=f"{acc_id}-threads-{bio_num}",
            remark=f"item:{product['itemId']}",
            topic=account.threads_topic,
        )
        tiktok_task_ids = geelark.publish_tiktok_video(
            env_id=account.geelark_env_id,
            video_url=vid_resource_url,
            video_desc=copy_data.tiktok_caption,
            schedule_at=schedule_tiktok,
            cover_url=img_resource_url,
            plan_name=f"{acc_id}-tiktok-{bio_num}",
            remark=f"item:{product['itemId']}|bio:#{bio_num}",
        )

        # Record in SQLite ONLY after live GeeLark dispatch succeeds
        db.record_post(
            acc_id,
            product["itemId"],
            product["productName"],
            bio_num,
            threads_link,
            tiktok_link,
            price_min=str(product.get("priceMin", "")),
            image_url=product.get("imageUrl", ""),
            threads_task_id=threads_task_id,
            tiktok_task_id=",".join(tiktok_task_ids),
        )
        logger.info(
            "[%s] Dispatched #%d: %s | threads_task=%s tiktok_tasks=%s",
            acc_id,
            bio_num,
            product["productName"][:45],
            threads_task_id,
            tiktok_task_ids,
        )

    if active_vo_path and active_vo_path.exists() and not settings.keep_work_files and not dry_run:
        active_vo_path.unlink(missing_ok=True)
    if not settings.keep_work_files and not dry_run:
        img_path.unlink(missing_ok=True)
        vid_path.unlink(missing_ok=True)

    return {
        "account_id": acc_id,
        "item_id": str(product["itemId"]),
        "product_name": product["productName"],
        "bio_number": bio_num,
        "threads_link": threads_link,
        "tiktok_link": tiktok_link,
        "threads_title": threads_title,
        "copy": copy_data.to_dict(),
        "video_path": str(vid_path),
        "image_path": str(img_path),
        "voiceover_path": str(active_vo_path) if active_vo_path else None,
        "threads_task_id": threads_task_id,
        "tiktok_task_ids": tiktok_task_ids,
        "dry_run": dry_run,
    }


def _select_accounts(accounts: list[AccountConfig], account_filter: str | None) -> list[AccountConfig]:
    if not account_filter:
        return accounts
    selected = [a for a in accounts if a.account_id == account_filter]
    if not selected:
        valid = ", ".join(a.account_id for a in accounts)
        raise SystemExit(f"Account '{account_filter}' not found. Available: {valid}")
    return selected


def cmd_run(args: argparse.Namespace, settings: Settings) -> int:
    db = AffiliateTrackerDB(settings.db_path)
    db.init_db()
    accounts = _select_accounts(load_accounts(settings.accounts_path), args.account)

    shopee: ShopeeAffiliateClient | None = None
    geelark: GeeLarkClient | None = None
    copywriter: Copywriter | None = None

    if settings.llm_api_key and not args.fallback_copy:
        copywriter = Copywriter(
            api_key=settings.llm_api_key,
            base_url=settings.llm_base_url,
            model=settings.llm_model,
        )

    if not args.dry_run:
        shopee = ShopeeAffiliateClient(
            app_id=settings.shopee_app_id,
            secret=settings.shopee_secret,
            endpoint=settings.shopee_endpoint,
        )
        geelark = GeeLarkClient(
            base_url=settings.geelark_base_url,
            api_token=settings.geelark_api_token,
            app_id=settings.geelark_app_id,
            api_key=settings.geelark_api_key,
        )

    results: list[dict[str, Any]] = []
    errors = 0
    for idx, acc in enumerate(accounts):
        try:
            res = run_for_account(
                acc,
                settings=settings,
                db=db,
                shopee=shopee,
                copywriter=copywriter,
                geelark=geelark,
                dry_run=args.dry_run,
                no_tts=args.no_tts,
            )
            if res:
                results.append(res)
        except Exception as exc:
            errors += 1
            logger.exception("[%s] Pipeline error: %s", acc.account_id, exc)

        is_last = idx == len(accounts) - 1
        if not is_last and not args.no_stagger and not args.dry_run:
            delay = random.randint(settings.stagger_min_seconds, settings.stagger_max_seconds)
            logger.info("Staggering next account by %ds...", delay)
            time.sleep(delay)

    if not args.dry_run and results:
        db.export_all_bio_sites(load_accounts(settings.accounts_path), settings.bio_export_dir)
        logger.info("Updated bio-link JSON exports in %s", settings.bio_export_dir)

    if args.json:
        print(json.dumps(results, indent=2, ensure_ascii=False))

    return 1 if errors else 0


def cmd_test_media(args: argparse.Namespace, settings: Settings) -> int:
    out_dir = Path(args.out_dir) if args.out_dir else (settings.work_dir / "media_test")
    out_dir.mkdir(parents=True, exist_ok=True)

    img_path = Path(args.image) if args.image else _create_placeholder_image(
        out_dir / "sample.jpg", "Rak Dapur Minimalis"
    )
    vo_path: Path | None = None
    if not args.no_tts:
        vo_path = generate_voiceover(
            args.tts_text,
            out_dir / "test_vo.mp3",
            voice=args.voice or settings.tts_voice,
            rate=settings.tts_rate,
        )
        logger.info("Generated voiceover: %s (%.2fs)", vo_path, get_audio_duration(vo_path))

    bgm_path = Path(args.bgm) if args.bgm else settings.bgm_path
    out_mp4 = out_dir / "test_final.mp4"
    make_unique_video(
        input_image_path=img_path,
        output_mp4=out_mp4,
        overlay_text=args.overlay,
        voiceover_path=vo_path,
        bgm_path=bgm_path,
        font_path=settings.font_path,
        ffmpeg_bin=settings.ffmpeg_path,
        ffprobe_bin=settings.ffprobe_path,
    )
    logger.info("Rendered 9:16 TikTok test video: %s (%d bytes)", out_mp4, out_mp4.stat().st_size)
    return 0


def cmd_export_bio(args: argparse.Namespace, settings: Settings) -> int:
    db = AffiliateTrackerDB(settings.db_path)
    db.init_db()
    accounts = load_accounts(settings.accounts_path)
    out_dir = Path(args.out_dir) if args.out_dir else settings.bio_export_dir
    written = db.export_all_bio_sites(accounts, out_dir)
    for acc_id, path in written.items():
        logger.info("[%s] Exported bio JSON -> %s", acc_id, path)
    return 0


def cmd_list_phones(args: argparse.Namespace, settings: Settings) -> int:
    geelark = GeeLarkClient(
        base_url=settings.geelark_base_url,
        api_token=settings.geelark_api_token,
        app_id=settings.geelark_app_id,
        api_key=settings.geelark_api_key,
    )
    data = geelark.list_phones(page=args.page, page_size=args.page_size)
    print(json.dumps(data, indent=2, ensure_ascii=False))
    return 0


def cmd_warmup(args: argparse.Namespace, settings: Settings) -> int:
    accounts = _select_accounts(load_accounts(settings.accounts_path), args.account)
    geelark = GeeLarkClient(
        base_url=settings.geelark_base_url,
        api_token=settings.geelark_api_token,
        app_id=settings.geelark_app_id,
        api_key=settings.geelark_api_key,
    )
    base_ts = int(time.time()) + 60
    for idx, acc in enumerate(accounts):
        task_ids = geelark.schedule_tiktok_warmup(
            env_id=acc.geelark_env_id,
            schedule_at=base_ts + idx * 120,
            action=args.action,
            duration_minutes=args.duration,
            keywords=acc.keywords[:2] if args.action == "search video" else None,
            plan_name=f"{acc.account_id}-warmup",
        )
        logger.info("[%s] Scheduled TikTok warmup (%d min): %s", acc.account_id, args.duration, task_ids)
    return 0


def cmd_status(args: argparse.Namespace, settings: Settings) -> int:
    db = AffiliateTrackerDB(settings.db_path)
    db.init_db()
    accounts = load_accounts(settings.accounts_path)
    summary_by_id = {row["account_id"]: row for row in db.get_summary()}

    report = []
    for acc in accounts:
        row = summary_by_id.get(acc.account_id, {})
        report.append(
            {
                "account_id": acc.account_id,
                "niche_keyword": acc.niche_keyword,
                "bio_link_slug": acc.bio_link_slug,
                "geelark_env_id": acc.geelark_env_id,
                "tts_voice": acc.tts_voice or settings.tts_voice,
                "total_posts": row.get("total_posts", 0),
                "latest_bio_number": row.get("latest_bio_number", 0),
                "last_posted_at": row.get("last_posted_at"),
            }
        )
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Shopee Affiliate 5-Account Automation Pipeline (Threads + TikTok via GeeLark)."
    )
    parser.add_argument("--env", help="Optional path to .env file", default=None)
    sub = parser.add_subparsers(dest="command")

    p_run = sub.add_parser("run", help="Run the Shopee -> LLM -> FFmpeg -> GeeLark pipeline")
    p_run.add_argument("--account", help="Only run a single account_id (e.g., acc01)")
    p_run.add_argument("--dry-run", action="store_true", help="Render media locally without calling Shopee/GeeLark")
    p_run.add_argument("--fallback-copy", action="store_true", help="Use offline Indonesian copy template instead of LLM")
    p_run.add_argument("--no-tts", action="store_true", help="Skip Edge-TTS voiceover generation")
    p_run.add_argument("--no-stagger", action="store_true", help="Skip sleep delay between accounts")
    p_run.add_argument("--json", action="store_true", help="Print run summary as JSON")

    p_media = sub.add_parser("test-media", help="Test local Edge-TTS + FFmpeg 9:16 video rendering")
    p_media.add_argument("--image", help="Path to sample product image (auto-generated if omitted)")
    p_media.add_argument("--overlay", default="Rak dapur estetik di bawah 50rb!", help="Overlay hook text")
    p_media.add_argument(
        "--tts-text",
        default="Rak dapur estetik di bawah lima puluh ribu! Spill nomor dua belas di bio ya.",
        help="Indonesian voiceover script",
    )
    p_media.add_argument("--voice", help="Override Edge-TTS voice (e.g., id-ID-ArdiNeural)")
    p_media.add_argument("--bgm", help="Optional path to local BGM audio file")
    p_media.add_argument("--no-tts", action="store_true", help="Render silent/BGM-only 7s video")
    p_media.add_argument("--out-dir", help="Output folder for rendered test assets")

    p_bio = sub.add_parser("export-bio", help="Export SQLite bio links to bio-site/data/*.json")
    p_bio.add_argument("--out-dir", help="Output directory (defaults to BIO_EXPORT_DIR)")

    p_phones = sub.add_parser("list-phones", help="Query GeeLark cloud phones to find geelark_env_id")
    p_phones.add_argument("--page", type=int, default=1)
    p_phones.add_argument("--page-size", type=int, default=50)

    p_warm = sub.add_parser("warmup", help="Schedule TikTok account warmup tasks via GeeLark")
    p_warm.add_argument("--account", help="Single account_id to warm up (all accounts if omitted)")
    p_warm.add_argument("--action", default="browse video", choices=["browse video", "search video"])
    p_warm.add_argument("--duration", type=int, default=10, help="Warmup browsing duration in minutes")

    sub.add_parser("status", help="Show per-account post stats and latest bio numbers")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    # Default to `run` if invoked directly with no subcommand (cron compatibility)
    raw_argv = sys.argv[1:] if argv is None else argv
    if not raw_argv:
        raw_argv = ["run"]
    args = parser.parse_args(raw_argv)
    settings = load_settings(env_file=args.env)

    dispatch = {
        "run": cmd_run,
        "test-media": cmd_test_media,
        "export-bio": cmd_export_bio,
        "list-phones": cmd_list_phones,
        "warmup": cmd_warmup,
        "status": cmd_status,
    }
    handler = dispatch.get(args.command)
    if handler is None:
        parser.print_help()
        return 2
    return handler(args, settings)


if __name__ == "__main__":
    raise SystemExit(main())
