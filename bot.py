
import os
import re
import logging
import tempfile
import subprocess
from pathlib import Path

from telegram import Update
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    ContextTypes,
    filters,
)

TOKEN = os.getenv("BOT_TOKEN")
MAX_CLIP_SECONDS = 60
MIN_CLIP_SECONDS = 10
WHISPER_MODEL = "tiny"

logging.basicConfig(
    format="%(asctime)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

model = None


def run_command(command):
    subprocess.run(
        command,
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


def get_model():
    global model
    if model is None:
        from faster_whisper import WhisperModel
        model = WhisperModel(
            WHISPER_MODEL,
            device="cpu",
            compute_type="int8",
        )
    return model


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "🎬 Welcome to ClipMaster AI!\n\n"
        "Send a video or a permitted public YouTube link.\n\n"
        "Commands:\n"
        "/clip 30 - choose clip length (10–60 seconds)\n"
        "/mode smart - find interesting moments\n"
        "/mode split - split evenly\n\n"
        "I'll create vertical clips with subtitles."
    )


async def clip_length(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        seconds = int(context.args[0])
        if not MIN_CLIP_SECONDS <= seconds <= MAX_CLIP_SECONDS:
            raise ValueError
        context.user_data["clip_length"] = seconds
        await update.message.reply_text(
            f"✅ Clip length set to {seconds} seconds."
        )
    except (ValueError, IndexError):
        await update.message.reply_text(
            "Use /clip 30 (choose 10–60 seconds)."
        )


async def set_mode(update: Update, context: ContextTypes.DEFAULT_TYPE):
    mode = context.args[0].lower() if context.args else ""
    if mode not in ("smart", "split"):
        await update.message.reply_text(
            "Choose /mode smart or /mode split."
        )
        return
    context.user_data["mode"] = mode
    await update.message.reply_text(f"✅ Mode set to {mode}.")


def download_youtube(url, folder):
    output = str(folder / "source.%(ext)s")
    run_command([
        "yt-dlp",
        "--no-playlist",
        "--match-filter", "duration <= 3600",
        "-f", "best[height<=1080]/best",
        "-o", output,
        url,
    ])
    files = list(folder.glob("source.*"))
    if not files:
        raise RuntimeError("Video download failed.")
    return files[0]


def video_duration(path):
    result = subprocess.run(
        [
            "ffprobe", "-v", "error",
            "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1",
            str(path),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    return float(result.stdout.strip())


def smart_segments(path, seconds):
    segments, _ = get_model().transcribe(
        str(path),
        vad_filter=True,
    )
    words = [
        "goal", "amazing", "incredible", "wait", "wow",
        "unbelievable", "important", "secret", "mistake",
        "finally", "winner", "breaking", "surprise",
    ]

    candidates = []
    for segment in segments:
        text = segment.text.lower()
        score = sum(1 for word in words if word in text)
        if score:
            start = max(0, segment.start - seconds * 0.35)
            candidates.append((score, start))

    if not candidates:
        return None

    candidates.sort(reverse=True)
    chosen = []
    for score, start in candidates:
        if all(abs(start - old) > seconds for old in chosen):
            chosen.append(start)
        if len(chosen) >= 5:
            break
    return chosen


def make_subtitles(path, output_srt, start, duration):
    segments, _ = get_model().transcribe(
        str(path),
        vad_filter=True,
    )

    def stamp(value):
        value = max(0, value)
        hours = int(value // 3600)
        minutes = int((value % 3600) // 60)
        seconds = int(value % 60)
        millis = int((value - int(value)) * 1000)
        return f"{hours:02}:{minutes:02}:{seconds:02},{millis:03}"

    count = 0
    with open(output_srt, "w", encoding="utf-8") as file:
        for segment in segments:
            left = max(segment.start, start)
            right = min(segment.end, start + duration)
            if right <= left:
                continue
            count += 1
            file.write(
                f"{count}\n"
                f"{stamp(left - start)} --> {stamp(right - start)}\n"
                f"{segment.text.strip()}\n\n"
            )
    return count


def create_clip(source, output, start, duration, folder):
    srt = folder / "captions.srt"
    make_subtitles(source, srt, start, duration)

    # Escape the subtitle filename for FFmpeg's filter syntax.
    subtitle_path = str(srt.resolve()).replace("\\", "/")
    subtitle_path = subtitle_path.replace(":", r"\:").replace("'", r"\'")

    run_command([
        "ffmpeg", "-y", "-ss", str(start),
        "-i", str(source),
        "-t", str(duration),
        "-vf",
        "scale=720:1280:force_original_aspect_ratio=increase,"
        "crop=720:1280,"
        f"subtitles='{subtitle_path}':"
        "force_style='FontSize=18,Outline=2,Alignment=2'",
        "-c:v", "libx264",
        "-preset", "ultrafast",
        "-crf", "27",
        "-c:a", "aac",
        "-b:a", "128k",
        "-movflags", "+faststart",
        str(output),
    ])


async def process_video(message, context, source):
    seconds = context.user_data.get("clip_length", 30)
    mode = context.user_data.get("mode", "smart")

    with tempfile.TemporaryDirectory() as temp:
        folder = Path(temp)
        duration = video_duration(source)

        if duration <= 0:
            raise ValueError("Invalid video duration.")

        if mode == "smart":
            starts = smart_segments(source, seconds)
        else:
            starts = None

        if not starts:
            starts = list(range(0, int(duration), seconds))

        starts = [
            start for start in starts
            if start < duration and min(seconds, duration - start) >= 5
        ][:10]

        await message.reply_text(
            f"⏳ Creating {len(starts)} clips. Please wait..."
        )

        for index, start in enumerate(starts, 1):
            length = min(seconds, duration - start)
            output = folder / f"clip_{index:02}.mp4"

            create_clip(
                source,
                output,
                start,
                length,
                folder,
            )

            with output.open("rb") as video_file:
                await message.reply_video(
                    video=video_file,
                    caption=f"🎬 Clip {index} | ClipMaster AI",
                    read_timeout=180,
                    write_timeout=180,
                )

        await message.reply_text("✅ Your clips are ready!")


async def handle_video(update: Update, context: ContextTypes.DEFAULT_TYPE):
    message = update.message
    video = message.video or message.document

    if not video:
        return

    if message.document and not (
        message.document.mime_type or ""
    ).startswith("video/"):
        await message.reply_text("Please send a video file.")
        return

    await message.reply_text("📥 Downloading your video...")

    try:
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / "input_video"
            file = await context.bot.get_file(video.file_id)
            await file.download_to_drive(custom_path=str(source))
            await process_video(message, context, source)

    except Exception:
        logger.exception("Video processing failed")
        await message.reply_text(
            "❌ I couldn't process that video. Try a shorter video."
        )


async def handle_link(update: Update, context: ContextTypes.DEFAULT_TYPE):
    message = update.message
    match = re.search(
        r"https?://(?:www\.)?(?:youtube\.com|youtu\.be)/\S+",
        message.text or "",
    )

    if not match:
        return

    url = match.group(0).rstrip(".,)")
    await message.reply_text("📥 Checking the video link...")

    try:
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            source = download_youtube(url, folder)
            await process_video(message, context, source)

    except Exception:
        logger.exception("Link processing failed")
        await message.reply_text(
            "❌ I couldn't access that link. Try a public video "
            "you own or have permission to use."
        )


def main():
    if not TOKEN:
        raise RuntimeError("BOT_TOKEN is missing.")

    app = Application.builder().token(TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("clip", clip_length))
    app.add_handler(CommandHandler("mode", set_mode))
    app.add_handler(
        MessageHandler(filters.VIDEO | filters.Document.VIDEO, handle_video)
    )
    app.add_handler(
        MessageHandler(filters.TEXT & ~filters.COMMAND, handle_link)
    )
    app.run_polling()


if __name__ == "__main__":
    main()
