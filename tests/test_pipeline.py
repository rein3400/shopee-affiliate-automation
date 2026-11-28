from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

import pipeline
from shopee_aff.config import AccountConfig, load_accounts, load_settings
from shopee_aff.copywriter import CopyResult, Copywriter, build_threads_title, sanitize_copy
from shopee_aff.db import AffiliateTrackerDB
from shopee_aff.geelark import GeeLarkAPIError, GeeLarkClient, build_geelark_key_signature
from shopee_aff.media import (
    clean_tts_text,
    escape_ffmpeg_filter_path,
    generate_voiceover,
    get_audio_duration,
    make_unique_video,
    resolve_ffmpeg_binaries,
)
from shopee_aff.shopee import ShopeeAPIError, ShopeeAffiliateClient, build_shopee_signature


def _ffprobe_json(media_path: Path) -> dict:
    _, fp = resolve_ffmpeg_binaries()
    kwargs = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)} if sys.platform == "win32" else {}
    out = subprocess.check_output(
        [fp, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(media_path)],
        text=True,
        **kwargs,
    )
    return json.loads(out)


def _create_sample_jpg(path: Path) -> Path:
    img = Image.new("RGB", (800, 800), color=(40, 120, 200))
    img.save(path, format="JPEG")
    return path


def _create_sine_bgm(path: Path, seconds: float = 3.0) -> Path:
    ff, _ = resolve_ffmpeg_binaries()
    kwargs = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)} if sys.platform == "win32" else {}
    subprocess.run(
        [
            ff, "-y", "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}",
            "-c:a", "libmp3lame", "-b:a", "96k", str(path),
        ],
        check=True,
        capture_output=True,
        **kwargs,
    )
    return path


# ==========================================
# 1. CONFIG & ACCOUNTS TESTS
# ==========================================
def test_default_accounts_json_has_five_valid_accounts():
    accounts = load_accounts(ROOT / "accounts.json")
    assert len(accounts) == 5
    assert [a.account_id for a in accounts] == ["acc01", "acc02", "acc03", "acc04", "acc05"]
    voices = {a.tts_voice for a in accounts}
    assert "id-ID-GadisNeural" in voices
    assert "id-ID-ArdiNeural" in voices


# ==========================================
# 2. SQLITE DEDUP & BIO-LINK TRACKER TESTS
# ==========================================
def test_sqlite_dedup_sequential_bio_and_export(tmp_path: Path):
    db = AffiliateTrackerDB(tmp_path / "tracker.db")
    db.init_db()

    assert not db.is_already_posted("acc01", "item_1")
    assert db.get_next_bio_number("acc01") == 1

    db.record_post(
        "acc01", "item_1", "Rak Dapur Minimalis", 1,
        "https://s.shopee.co.id/th1", "https://s.shopee.co.id/tt1",
        price_min="49000", image_url="https://img.example/1.jpg",
    )
    assert db.is_already_posted("acc01", "item_1")
    assert not db.is_already_posted("acc02", "item_1")
    assert db.get_next_bio_number("acc01") == 2
    assert db.get_next_bio_number("acc02") == 1

    # Duplicate (account_id, item_id) must be rejected by UNIQUE constraint
    with pytest.raises(Exception):
        db.record_post(
            "acc01", "item_1", "Duplicate", 2,
            "https://s.shopee.co.id/th2", "https://s.shopee.co.id/tt2",
        )

    db.record_post(
        "acc01", "item_2", "Tempat Bumbu Aesthetic", 2,
        "https://s.shopee.co.id/th2", "https://s.shopee.co.id/tt2",
        price_min="35000",
    )

    out_json = tmp_path / "bio" / "acc01-home.json"
    exported = db.export_bio_json("acc01", out_json)
    assert len(exported) == 2
    # Ordered DESC by bio_number so newest item appears first on bio page
    assert exported[0]["number"] == 2
    assert exported[0]["url"] == "https://s.shopee.co.id/tt2"
    assert exported[1]["number"] == 1
    assert json.loads(out_json.read_text(encoding="utf-8")) == exported


# ==========================================
# 3. SHOPEE AFFILIATE GRAPHQL CLIENT TESTS
# ==========================================
def test_shopee_signature_and_graphql_requests():
    sig = build_shopee_signature("12345", "1700000000", '{"query":"{a}","variables":{}}', "mysecret")
    expected = hashlib.sha256(b'123451700000000{"query":"{a}","variables":{}}mysecret').hexdigest()
    assert sig == expected

    fake_session = MagicMock()
    resp = MagicMock()
    resp.status_code = 200
    resp.raise_for_status.return_value = None
    resp.json.return_value = {
        "data": {
            "productOfferV2": {
                "nodes": [
                    {
                        "itemId": 999,
                        "productName": "Rak Dapur Besi",
                        "priceMin": "45000",
                        "imageUrl": "https://img.example/999.jpg",
                        "productLink": "https://shopee.co.id/item-999",
                    }
                ],
                "pageInfo": {"page": 1, "limit": 20, "hasNextPage": False},
            }
        }
    }
    fake_session.post.return_value = resp

    client = ShopeeAffiliateClient("app_1", "sec_1", session=fake_session)
    found = client.fetch_fresh_product("acc01", ["rak dapur"], lambda a, i: False)
    assert found is not None
    assert found["itemId"] == 999

    call_headers = fake_session.post.call_args.kwargs["headers"]
    assert call_headers["Authorization"].startswith("SHA256 Credential=app_1,Timestamp=")
    assert ",Signature=" in call_headers["Authorization"]


def test_shopee_graphql_errors_raise():
    fake_session = MagicMock()
    resp = MagicMock()
    resp.raise_for_status.return_value = None
    resp.json.return_value = {"errors": [{"message": "Invalid signature"}]}
    fake_session.post.return_value = resp

    client = ShopeeAffiliateClient("app_1", "sec_1", session=fake_session)
    with pytest.raises(ShopeeAPIError, match="Invalid signature"):
        client.search_products("rak")


# ==========================================
# 4. GEELARK OFFICIAL OPENAPI CONTRACT TESTS
# ==========================================
def test_geelark_key_signature_matches_official_doc_vector():
    """Exact test vector from GeeLark/geelark-openapi docs/en/User Guide/Cloud Phone/Request_Instructions.md."""
    sign = build_geelark_key_signature(
        app_id="eH6gQR4oHr3FsZpI36La01IW",
        trace_id="db6094ab-3797-4186-84d5-b0b58eebad56",
        ts_ms="1716972892166",
        nonce="db6094",
        api_key="YjmFIUuq0oJgSDJ42fxLEb6R1qjjqf",
    )
    assert sign == "6280C080AF7C3CCE168F15C913E3444A00A618CB0E16038EED9811D6E3366BDD"


def test_geelark_verified_endpoints_and_payloads(tmp_path: Path):
    fake_session = MagicMock()
    sample_file = tmp_path / "video.mp4"
    sample_file.write_bytes(b"fake-mp4-bytes")

    def fake_post(url, headers, json, timeout):
        r = MagicMock()
        r.raise_for_status.return_value = None
        assert headers["Authorization"] == "Bearer test_tok"
        assert headers["traceId"]
        if url.endswith("/open/v1/upload/getUrl"):
            assert json == {"fileType": "mp4"}
            r.json.return_value = {
                "code": 0,
                "msg": "success",
                "data": {
                    "uploadUrl": "https://oss.example/upload/123",
                    "resourceUrl": "https://material.geelark.com/123.mp4",
                },
            }
        elif url.endswith("/open/v1/rpa/task/threadsImage"):
            assert json["id"] == "ENV_1"
            assert json["images"] == ["https://material.geelark.com/123.jpg"]
            assert len(json["title"]) <= 500
            r.json.return_value = {"code": 0, "msg": "success", "data": {"taskId": "th_task_1"}}
        elif url.endswith("/open/v1/task/add"):
            assert json["taskType"] == 1
            assert json["list"][0]["envId"] == "ENV_1"
            assert json["list"][0]["video"] == "https://material.geelark.com/123.mp4"
            r.json.return_value = {"code": 0, "msg": "success", "data": {"taskIds": ["tt_task_1"]}}
        else:
            raise AssertionError(f"Unexpected endpoint: {url}")
        return r

    put_resp = MagicMock()
    put_resp.raise_for_status.return_value = None
    fake_session.post.side_effect = fake_post
    fake_session.put.return_value = put_resp

    gl = GeeLarkClient(api_token="test_tok", session=fake_session)
    res_url = gl.upload_temp_file(sample_file)
    assert res_url == "https://material.geelark.com/123.mp4"
    fake_session.put.assert_called_once()

    th_id = gl.publish_threads_image(
        env_id="ENV_1",
        title="Hook seru\n\nCek di sini https://s.shopee.co.id/abc",
        images=["https://material.geelark.com/123.jpg"],
        schedule_at=1750000000,
    )
    assert th_id == "th_task_1"

    tt_ids = gl.publish_tiktok_video(
        env_id="ENV_1",
        video_url=res_url,
        video_desc="Spill nomor #1 di bio!",
        schedule_at=1750000180,
    )
    assert tt_ids == ["tt_task_1"]


def test_geelark_nonzero_code_raises():
    fake_session = MagicMock()
    r = MagicMock()
    r.raise_for_status.return_value = None
    r.json.return_value = {"code": 41001, "msg": "balance not enough", "traceId": "T1"}
    fake_session.post.return_value = r

    gl = GeeLarkClient(api_token="tok", session=fake_session)
    with pytest.raises(GeeLarkAPIError, match="41001"):
        gl.list_phones()


# ==========================================
# 5. COPYWRITER SANITIZATION & GUARD TESTS
# ==========================================
def test_copywriter_blocks_shopee_in_tiktok_and_enforces_limits():
    raw = {
        "threads_post": "A" * 480,
        "threads_reply": "Cek langsung di sini ya",
        "tiktok_caption": "Beli di Shopee murah banget! #ShopeeHaul #racun",
        "tiktok_overlay": "Diskon Shopee 50rb!",
    }
    res = sanitize_copy(
        raw,
        bio_number=14,
        threads_link="https://s.shopee.co.id/xyz",
        product_name="Rak Dapur",
        price_min="49000",
    )
    assert "shopee" not in res.tiktok_caption.lower()
    assert "shopee" not in res.tiktok_overlay.lower()
    assert "#14" in res.tiktok_caption
    assert "https://s.shopee.co.id/xyz" in res.threads_reply

    title = build_threads_title(res, max_len=500)
    assert len(title) <= 500
    assert "https://s.shopee.co.id/xyz" in title


def test_copywriter_parses_llm_json_with_fences():
    fake_client = MagicMock()
    fake_client.chat.completions.create.return_value = SimpleNamespace(
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(
                    content=(
                        '```json\n'
                        '{"threads_post":"Beneran kepake!","threads_reply":"Linknya: https://s.shopee.co.id/1",'
                        '"tiktok_caption":"Worth it parah! Spill nomor #5 di bio. #racun",'
                        '"tiktok_overlay":"Wajib punya di dapur!"}\n'
                        '```'
                    )
                )
            )
        ]
    )
    cw = Copywriter(api_key="dummy", client=fake_client)
    res = cw.generate("Rak Dapur", "49000", 5, "https://s.shopee.co.id/1")
    assert isinstance(res, CopyResult)
    assert res.tiktok_overlay == "Wajib punya di dapur!"
    assert "#5" in res.tiktok_caption


# ==========================================
# 6. REAL FFMPEG + EDGE-TTS MEDIA E2E TESTS
# ==========================================
def test_escape_ffmpeg_filter_path_windows_colons():
    escaped = escape_ffmpeg_filter_path(r"C:\Windows\Fonts\arialbd.ttf")
    assert "\\" not in escaped.replace(r"\:", "").replace(r"\'", "")
    if sys.platform == "win32":
        assert escaped.startswith(r"C\:/")


def test_clean_tts_text_strips_hashtags_and_urls():
    cleaned = clean_tts_text("Spill nomor #12 di bio! https://example.com #racunbarang #fyp 🔥")
    assert "#" not in cleaned
    assert "http" not in cleaned
    assert "Spill nomor" in cleaned


def test_real_ffmpeg_silent_bgm_vo_and_mixed_videos(tmp_path: Path):
    """Real E2E media test: renders all 4 FFmpeg modes and verifies via ffprobe."""
    img = _create_sample_jpg(tmp_path / "product.jpg")
    bgm = _create_sine_bgm(tmp_path / "bgm.mp3", seconds=3.0)

    # Mode 1: Silent video with colons & quotes in overlay text (tests safe drawtext escaping!)
    silent_mp4 = make_unique_video(
        img,
        tmp_path / "silent.mp4",
        "Promo: Cuma 49rb! 'Wajib' cek di bio",
        default_duration=2.0,
    )
    info1 = _ffprobe_json(silent_mp4)
    v_streams = [s for s in info1["streams"] if s["codec_type"] == "video"]
    a_streams = [s for s in info1["streams"] if s["codec_type"] == "audio"]
    assert len(v_streams) == 1
    assert len(a_streams) == 0
    assert v_streams[0]["width"] == 1080 and v_streams[0]["height"] == 1920
    assert not silent_mp4.with_suffix(".overlay.txt").exists()

    # Mode 2: BGM only
    bgm_mp4 = make_unique_video(
        img,
        tmp_path / "bgm_only.mp4",
        "Rak dapur estetik di bawah 50rb!",
        bgm_path=bgm,
        default_duration=2.5,
    )
    info2 = _ffprobe_json(bgm_mp4)
    assert any(s["codec_type"] == "audio" for s in info2["streams"])

    # Mode 3: Real Edge-TTS Indonesian neural voiceover only (no BGM)
    vo_mp3 = generate_voiceover(
        "Rak dapur estetik di bawah lima puluh ribu! Spill nomor dua belas di bio ya. #racunbarang",
        tmp_path / "vo.mp3",
        voice="id-ID-GadisNeural",
    )
    vo_dur = get_audio_duration(vo_mp3)
    assert vo_dur > 1.0

    vo_only_mp4 = make_unique_video(
        img,
        tmp_path / "vo_only.mp4",
        "Rak dapur estetik di bawah 50rb!",
        voiceover_path=vo_mp3,
    )
    info3 = _ffprobe_json(vo_only_mp4)
    assert any(s["codec_type"] == "audio" and s["codec_name"] == "aac" for s in info3["streams"])

    # Mode 4: Real Edge-TTS + BGM 15% ducking mix
    mixed_mp4 = make_unique_video(
        img,
        tmp_path / "mixed.mp4",
        "Rak dapur estetik di bawah 50rb!",
        voiceover_path=vo_mp3,
        bgm_path=bgm,
    )
    info4 = _ffprobe_json(mixed_mp4)
    v4 = [s for s in info4["streams"] if s["codec_type"] == "video"][0]
    a4 = [s for s in info4["streams"] if s["codec_type"] == "audio"][0]
    assert v4["width"] == 1080 and v4["height"] == 1920
    assert a4["codec_name"] == "aac"
    out_dur = float(info4["format"]["duration"])
    assert abs(out_dur - (vo_dur + 0.5)) < 0.7

    # Uniqueness check: rendering twice produces different file hashes due to random jitter/crop
    mixed_mp4_b = make_unique_video(
        img,
        tmp_path / "mixed_b.mp4",
        "Rak dapur estetik di bawah 50rb!",
        voiceover_path=vo_mp3,
        bgm_path=bgm,
    )
    h1 = hashlib.sha256(mixed_mp4.read_bytes()).hexdigest()
    h2 = hashlib.sha256(mixed_mp4_b.read_bytes()).hexdigest()
    assert h1 != h2


# ==========================================
# 7. FULL PIPELINE ORCHESTRATION E2E TEST
# ==========================================
def test_full_pipeline_mocked_live_dispatch_and_bio_export(tmp_path: Path, monkeypatch):
    accounts_file = tmp_path / "accounts.json"
    accounts_file.write_text(
        json.dumps(
            [
                {
                    "account_id": "acc01",
                    "niche_keyword": "rak dapur minimalis",
                    "geelark_env_id": "ENV_1",
                    "bio_link_slug": "acc01-home",
                    "tts_voice": "id-ID-GadisNeural",
                }
            ]
        ),
        encoding="utf-8",
    )
    sample_jpg = _create_sample_jpg(tmp_path / "downloaded.jpg")

    monkeypatch.setenv("DB_PATH", str(tmp_path / "test.db"))
    monkeypatch.setenv("ACCOUNTS_PATH", str(accounts_file))
    monkeypatch.setenv("WORK_DIR", str(tmp_path / "work"))
    monkeypatch.setenv("BIO_EXPORT_DIR", str(tmp_path / "bio-data"))
    monkeypatch.setenv("LLM_API_KEY", "")
    monkeypatch.setenv("ENABLE_TTS", "false")
    settings = load_settings(base_dir=tmp_path)

    db = AffiliateTrackerDB(settings.db_path)
    db.init_db()

    fake_shopee = MagicMock(spec=ShopeeAffiliateClient)
    fake_shopee.fetch_fresh_product.return_value = {
        "itemId": "ITEM_777",
        "productName": "Rak Dapur Aesthetic 3 Susun",
        "priceMin": "49000",
        "imageUrl": "https://img.example/777.jpg",
        "productLink": "https://shopee.co.id/product/777",
    }
    fake_shopee.generate_short_link.side_effect = [
        "https://s.shopee.co.id/th_777",
        "https://s.shopee.co.id/tt_777",
    ]

    fake_geelark = MagicMock(spec=GeeLarkClient)
    fake_geelark.upload_temp_file.side_effect = [
        "https://material.geelark.com/img777.jpg",
        "https://material.geelark.com/vid777.mp4",
    ]
    fake_geelark.publish_threads_image.return_value = "TASK_TH_777"
    fake_geelark.publish_tiktok_video.return_value = ["TASK_TT_777"]

    monkeypatch.setattr(
        pipeline,
        "download_image",
        lambda url, dest, timeout=20: dest.write_bytes(sample_jpg.read_bytes()) and dest,
    )

    acc = load_accounts(accounts_file)[0]
    res = pipeline.run_for_account(
        acc,
        settings=settings,
        db=db,
        shopee=fake_shopee,
        copywriter=None,
        geelark=fake_geelark,
        dry_run=False,
        no_tts=True,
    )

    assert res is not None
    assert res["bio_number"] == 1
    assert res["threads_task_id"] == "TASK_TH_777"
    assert res["tiktok_task_ids"] == ["TASK_TT_777"]
    assert db.is_already_posted("acc01", "ITEM_777")
    assert db.get_next_bio_number("acc01") == 2

    # Export bio JSON and check structure
    written = db.export_all_bio_sites([acc], settings.bio_export_dir)
    bio_items = json.loads(written["acc01"].read_text(encoding="utf-8"))
    assert len(bio_items) == 1
    assert bio_items[0]["number"] == 1
    assert bio_items[0]["url"] == "https://s.shopee.co.id/tt_777"
