from __future__ import annotations

import asyncio
import os
import random
import re
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

import edge_tts

from .config import detect_bold_font

URL_OR_HASHTAG_RE = re.compile(r"(#\S+|https?://\S+)")
EMOJI_RE = re.compile(
    "["
    "\U0001F300-\U0001F6FF"
    "\U0001F900-\U0001FAFF"
    "\u2600-\u27BF"
    "]+",
    flags=re.UNICODE,
)


def _subprocess_kwargs() -> dict[str, object]:
    """Prevent terminal windows from flashing on Windows when invoking ffmpeg/ffprobe."""
    kwargs: dict[str, object] = {}
    if sys.platform == "win32":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    return kwargs


def resolve_ffmpeg_binaries(
    ffmpeg_path: str | None = None,
    ffprobe_path: str | None = None,
) -> tuple[str, str]:
    """Locate ffmpeg and ffprobe from explicit config, PATH, or static-ffmpeg."""
    ff = ffmpeg_path or shutil.which("ffmpeg")
    fp = ffprobe_path or shutil.which("ffprobe")

    if not ff or not fp:
        try:
            import static_ffmpeg

            static_ffmpeg.add_paths()
            ff = ff or shutil.which("ffmpeg")
            fp = fp or shutil.which("ffprobe")
        except Exception:
            pass

    if not ff or not fp:
        raise RuntimeError(
            "ffmpeg and ffprobe are required. Install ffmpeg on PATH, set FFMPEG_PATH/FFPROBE_PATH, "
            "or install the 'static-ffmpeg' package in your virtual environment."
        )
    return ff, fp


def escape_ffmpeg_filter_path(path: str | Path) -> str:
    """Escape a filesystem path for FFmpeg drawtext fontfile=/textfile= options on Windows & POSIX."""
    normalized = str(Path(path).resolve()).replace("\\", "/")
    normalized = normalized.replace(":", r"\:")
    normalized = normalized.replace("'", r"\'")
    return normalized


def clean_tts_text(text: str) -> str:
    """Strip hashtags, URLs, and emojis so Edge-TTS reads natural Indonesian speech."""
    cleaned = URL_OR_HASHTAG_RE.sub("", text)
    cleaned = EMOJI_RE.sub("", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def generate_voiceover(
    text: str,
    output_mp3: str | Path,
    voice: str = "id-ID-GadisNeural",
    rate: str = "+8%",
) -> Path:
    """Generate an Indonesian neural voiceover MP3 using Edge-TTS."""
    clean_text = clean_tts_text(text)
    if not clean_text:
        raise ValueError("Voiceover text is empty after stripping hashtags/URLs.")

    out_path = Path(output_mp3)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    async def _run() -> None:
        communicate = edge_tts.Communicate(clean_text, voice=voice, rate=rate)
        await communicate.save(str(out_path))

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        asyncio.run(_run())
    else:
        # Handle invocation from inside an already running event loop safely
        loop = asyncio.new_event_loop()
        try:
            loop.run_until_complete(_run())
        finally:
            loop.close()

    if not out_path.exists() or out_path.stat().st_size == 0:
        raise RuntimeError(f"Edge-TTS failed to create a non-empty audio file at {out_path}")
    return out_path


def get_audio_duration(
    audio_path: str | Path,
    *,
    ffprobe_bin: str | None = None,
) -> float:
    """Return audio duration in seconds via ffprobe."""
    _, fp = resolve_ffmpeg_binaries(ffprobe_path=ffprobe_bin)
    cmd = [
        fp,
        "-v",
        "error",
        "-show_entries",
        "format=duration",
        "-of",
        "default=noprint_wrappers=1:nokey=1",
        str(audio_path),
    ]
    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        check=True,
        **_subprocess_kwargs(),
    )
    return float(proc.stdout.strip())


def make_unique_video(
    input_image_path: str | Path,
    output_mp4: str | Path,
    overlay_text: str,
    voiceover_path: str | Path | None = None,
    bgm_path: str | Path | None = None,
    *,
    font_path: str | None = None,
    ffmpeg_bin: str | None = None,
    ffprobe_bin: str | None = None,
    default_duration: float = 7.0,
) -> Path:
    """
    Create a 9:16 (1080x1920) TikTok video with:
    - Burned-in wrapped Indonesian hook text in TikTok's upper-middle safe zone (y=h*0.18)
    - Slight random zoom/crop + speed jitter + stripped EXIF metadata for unique file hashes
    - Optional Edge-TTS voiceover (auto-adjusts video duration to VO + 0.5s)
    - Optional looped BGM (ducked to 15% when mixed with voiceover, or 30% standalone)
    """
    in_img = Path(input_image_path)
    if not in_img.exists():
        raise FileNotFoundError(f"Input image not found: {in_img}")

    out_path = Path(output_mp4)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    ff, fp = resolve_ffmpeg_binaries(ffmpeg_path=ffmpeg_bin, ffprobe_path=ffprobe_bin)
    resolved_font = detect_bold_font(font_path or os.getenv("FONT_PATH") or None)

    has_vo = bool(voiceover_path and Path(voiceover_path).exists())
    has_bgm = bool(bgm_path and Path(bgm_path).exists())

    duration = (
        round(get_audio_duration(voiceover_path, ffprobe_bin=fp) + 0.5, 2)
        if has_vo and voiceover_path
        else float(default_duration)
    )

    speed_jitter = round(random.uniform(0.98, 1.02), 3)
    # Subtle 1-3% random zoom/crop offset, color micro-shift, and safe-zone y jitter
    # ensure unique file & perceptual hashes across accounts even for the same product.
    crop_scale = round(random.uniform(1.012, 1.032), 4)
    scaled_w = int(round(1080 * crop_scale))
    scaled_h = int(round(1920 * crop_scale))
    crop_x = random.randint(0, max(0, scaled_w - 1080))
    crop_y = random.randint(0, max(0, scaled_h - 1920))
    brightness = round(random.uniform(-0.015, 0.015), 4)
    contrast = round(random.uniform(0.985, 1.015), 4)
    saturation = round(random.uniform(0.98, 1.02), 4)
    text_y_ratio = round(random.uniform(0.172, 0.192), 4)

    wrapped_lines = textwrap.wrap(overlay_text.strip(), width=18) or [overlay_text.strip() or " "]
    wrapped_text = "\n".join(wrapped_lines)
    text_file_path = out_path.with_suffix(".overlay.txt")
    text_file_path.write_text(wrapped_text, encoding="utf-8")

    try:
        escaped_font = escape_ffmpeg_filter_path(resolved_font)
        escaped_text = escape_ffmpeg_filter_path(text_file_path)

        video_chain = (
            f"[0:v]scale=1080:1920:force_original_aspect_ratio=decrease,"
            f"pad=1080:1920:(ow-iw)/2:(oh-ih)/2:color=black,"
            f"scale={scaled_w}:{scaled_h},"
            f"crop=1080:1920:{crop_x}:{crop_y},"
            f"eq=brightness={brightness}:contrast={contrast}:saturation={saturation},"
            f"setpts={speed_jitter}*PTS,"
            f"drawtext=fontfile='{escaped_font}':"
            f"textfile='{escaped_text}':"
            "fontsize=58:"
            "fontcolor=white:"
            "line_spacing=14:"
            "x=(w-text_w)/2:"
            f"y=h*{text_y_ratio}:"
            "box=1:"
            "boxcolor=black@0.65:"
            "boxborderw=24[vout]"
        )

        cmd: list[str] = [ff, "-y", "-loop", "1", "-framerate", "30", "-i", str(in_img)]

        if has_vo and has_bgm:
            cmd += ["-i", str(voiceover_path), "-stream_loop", "-1", "-i", str(bgm_path)]
            filter_complex = (
                f"{video_chain};"
                "[1:a]volume=1.0[vo];"
                "[2:a]volume=0.15[bgm];"
                "[vo][bgm]amix=inputs=2:duration=first:dropout_transition=2[aout]"
            )
            cmd += [
                "-filter_complex",
                filter_complex,
                "-map",
                "[vout]",
                "-map",
                "[aout]",
                "-c:a",
                "aac",
                "-b:a",
                "128k",
            ]
        elif has_vo:
            cmd += [
                "-i",
                str(voiceover_path),
                "-filter_complex",
                video_chain,
                "-map",
                "[vout]",
                "-map",
                "1:a",
                "-c:a",
                "aac",
                "-b:a",
                "128k",
            ]
        elif has_bgm:
            cmd += [
                "-stream_loop",
                "-1",
                "-i",
                str(bgm_path),
                "-filter_complex",
                f"{video_chain};[1:a]volume=0.30[aout]",
                "-map",
                "[vout]",
                "-map",
                "[aout]",
                "-c:a",
                "aac",
                "-b:a",
                "128k",
            ]
        else:
            cmd += [
                "-filter_complex",
                video_chain,
                "-map",
                "[vout]",
            ]

        cmd += [
            "-t",
            str(duration),
            "-r",
            "30",
            "-map_metadata",
            "-1",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "+faststart",
            str(out_path),
        ]

        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            **_subprocess_kwargs(),
        )
        if proc.returncode != 0:
            err_tail = (proc.stderr or proc.stdout or "").strip()[-800:]
            raise RuntimeError(f"FFmpeg failed (exit {proc.returncode}): {err_tail}")
    finally:
        if text_file_path.exists():
            text_file_path.unlink(missing_ok=True)

    return out_path
