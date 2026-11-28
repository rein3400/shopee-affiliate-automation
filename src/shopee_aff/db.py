from __future__ import annotations

import json
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from .config import AccountConfig


@dataclass(frozen=True)
class PostedItem:
    id: int
    account_id: str
    item_id: str
    product_name: str
    price_min: str
    image_url: str
    bio_number: int
    threads_link: str
    tiktok_link: str
    threads_task_id: str
    tiktok_task_id: str
    created_at: int


class AffiliateTrackerDB:
    """SQLite deduplication and sequential TikTok Link-in-Bio tracker."""

    def __init__(self, db_path: str | Path):
        self.db_path = Path(db_path)

    def _connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        return conn

    def init_db(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS posted_items (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    account_id TEXT NOT NULL,
                    item_id TEXT NOT NULL,
                    product_name TEXT NOT NULL,
                    price_min TEXT NOT NULL DEFAULT '',
                    image_url TEXT NOT NULL DEFAULT '',
                    bio_number INTEGER NOT NULL,
                    threads_link TEXT NOT NULL,
                    tiktok_link TEXT NOT NULL,
                    threads_task_id TEXT NOT NULL DEFAULT '',
                    tiktok_task_id TEXT NOT NULL DEFAULT '',
                    created_at INTEGER NOT NULL,
                    UNIQUE(account_id, item_id),
                    UNIQUE(account_id, bio_number)
                )
                """
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_posted_account_bio
                ON posted_items(account_id, bio_number DESC)
                """
            )

    def is_already_posted(self, account_id: str, item_id: str | int) -> bool:
        with self._connect() as conn:
            cur = conn.execute(
                "SELECT 1 FROM posted_items WHERE account_id = ? AND item_id = ?",
                (account_id, str(item_id)),
            )
            return cur.fetchone() is not None

    def get_next_bio_number(self, account_id: str) -> int:
        with self._connect() as conn:
            cur = conn.execute(
                "SELECT COALESCE(MAX(bio_number), 0) + 1 FROM posted_items WHERE account_id = ?",
                (account_id,),
            )
            row = cur.fetchone()
            return int(row[0]) if row else 1

    def record_post(
        self,
        account_id: str,
        item_id: str | int,
        product_name: str,
        bio_number: int,
        threads_link: str,
        tiktok_link: str,
        *,
        price_min: str = "",
        image_url: str = "",
        threads_task_id: str = "",
        tiktok_task_id: str = "",
        created_at: int | None = None,
    ) -> int:
        ts = int(time.time()) if created_at is None else int(created_at)
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO posted_items (
                    account_id, item_id, product_name, price_min, image_url,
                    bio_number, threads_link, tiktok_link,
                    threads_task_id, tiktok_task_id, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    account_id,
                    str(item_id),
                    product_name,
                    str(price_min),
                    image_url,
                    int(bio_number),
                    threads_link,
                    tiktok_link,
                    threads_task_id,
                    tiktok_task_id,
                    ts,
                ),
            )
            return int(cur.lastrowid)

    def get_account_items(self, account_id: str) -> list[PostedItem]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, account_id, item_id, product_name, price_min, image_url,
                       bio_number, threads_link, tiktok_link,
                       threads_task_id, tiktok_task_id, created_at
                FROM posted_items
                WHERE account_id = ?
                ORDER BY bio_number DESC
                """,
                (account_id,),
            ).fetchall()
        return [PostedItem(**dict(r)) for r in rows]

    def get_summary(self) -> list[dict[str, object]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT
                    account_id,
                    COUNT(*) AS total_posts,
                    COALESCE(MAX(bio_number), 0) AS latest_bio_number,
                    MAX(created_at) AS last_posted_at
                FROM posted_items
                GROUP BY account_id
                ORDER BY account_id ASC
                """
            ).fetchall()
        return [dict(r) for r in rows]

    def export_bio_json(self, account_id: str, output_file: str | Path) -> list[dict[str, object]]:
        rows = self.get_account_items(account_id)
        items = [
            {
                "number": item.bio_number,
                "title": item.product_name,
                "url": item.tiktok_link,
                "price_min": item.price_min,
                "image_url": item.image_url,
                "created_at": item.created_at,
            }
            for item in rows
        ]
        out_path = Path(output_file)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(items, indent=2, ensure_ascii=False), encoding="utf-8")
        return items

    def export_all_bio_sites(
        self, accounts: Iterable[AccountConfig], export_dir: str | Path
    ) -> dict[str, Path]:
        out_dir = Path(export_dir)
        out_dir.mkdir(parents=True, exist_ok=True)

        written: dict[str, Path] = {}
        manifest: list[dict[str, object]] = []
        for acc in accounts:
            slug_file = out_dir / f"{acc.bio_link_slug}.json"
            items = self.export_bio_json(acc.account_id, slug_file)
            written[acc.account_id] = slug_file
            manifest.append(
                {
                    "account_id": acc.account_id,
                    "slug": acc.bio_link_slug,
                    "niche": acc.niche_keyword,
                    "count": len(items),
                    "data_file": f"data/{acc.bio_link_slug}.json",
                }
            )

        manifest_path = out_dir / "accounts.json"
        manifest_path.write_text(
            json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8"
        )
        return written
