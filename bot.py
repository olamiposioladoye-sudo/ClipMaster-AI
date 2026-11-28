
import os
import logging
import asyncio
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

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "🎬 Welcome to ClipMaster AI!\n\n"
        "Send me a video and I'll split it into short clips.\n\n"
        "Use /clip 30 to choose a clip length (10–60 seconds)."
    )


async def clip_length(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        seconds = int(context.args[0])
        if not 10 <= seconds <= MAX_CLIP_SECONDS:
            raise ValueError
        context.user_data["clip_length"] = seconds
        await update.message.reply_text(f"Clip length set to {seconds} seconds.")
    except (ValueError, IndexError):
        await update.message.reply_text("Use /clip 30 (choose 10–60 seconds).")


async def handle_video(update: Update, context: ContextTypes.DEFAULT_TYPE):
    message = update.message
    video = message.video or message.document

    if not video:
        return

    if message.document and not (message.document.mime_type or "").startswith("video/"):
        await message.reply_text("Please send a video file.")
        return

    seconds = context.user_data.get("clip_length", 30)

    with tempfile.TemporaryDirectory() as temp_dir:
        source = Path(temp_dir) / "input_video"
        output_pattern = Path(temp_dir) / "clip_%03d.mp4"

        try:
            file = await context.bot.get_file(video.file_id)
            await file.download_to_drive(custom_path=str(source))

            probe = subprocess.run(
                [
                    "ffprobe", "-v", "error",
                    "-show_entries", "format=duration",
                    "-of", "default=noprint_wrappers=1:nokey=1",
                    str(source),
                ],
                capture_output=True, text=True, check=True,
            )
            duration = float(probe.stdout.strip())

            if duration <= 0:
                raise ValueError("Could not read video duration.")

            await message.reply_text("⏳ Processing your video...")

            subprocess.run(
                [
                    "ffmpeg", "-hide_banner", "-loglevel", "error",
                    "-i", str(source),
                    "-map", "0",
                    "-c", "copy",
                    "-f", "segment",
                    "-segment_time", str(seconds),
                    "-reset_timestamps", "1",
                    str(output_pattern),
                ],
                check=True,
            )

            clips = sorted(Path(temp_dir).glob("clip_*.mp4"))

            if not clips:
                await message.reply_text("I couldn't create clips from that video.")
                return

            for index, clip in enumerate(clips, start=1):
                with clip.open("rb") as video_file:
                    await message.reply_video(
                        video=video_file,
                        caption=f"🎬 Clip {index} — made with ClipMaster AI",
                        read_timeout=120,
                        write_timeout=120,
                    )

            await message.reply_text("✅ All available clips have been sent!")

        except Exception:
            logger.exception("Video processing failed")
            await message.reply_text(
                "Sorry, I couldn't process that video. Try another video file."
            )


def main():
    if not TOKEN:
        raise RuntimeError("BOT_TOKEN is missing. Configure it as an environment secret.")

    app = Application.builder().token(TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("clip", clip_length))
    app.add_handler(
        MessageHandler(filters.VIDEO | filters.Document.VIDEO, handle_video)
    )
    app.run_polling()


if __name__ == "__main__":
    main()
