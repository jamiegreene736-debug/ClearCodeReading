"""Normalize finished phone/editor exports without re-encoding the video."""

import json
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from django.core.files.uploadedfile import UploadedFile

from apps.social.exceptions import SocialError
from apps.social.veo import MAX_VIDEO_BYTES


def read_reel(upload: UploadedFile) -> bytes:
    if not upload.size or upload.size > MAX_VIDEO_BYTES:
        raise SocialError("Choose a nonempty video up to 64 MB.")
    if Path(upload.name or "").suffix.lower() not in {".mp4", ".mov"}:
        raise SocialError("Choose an MP4 or MOV video.")
    with TemporaryDirectory() as folder:
        source = Path(folder, "source")
        output = Path(folder, "reel.mp4")
        with source.open("wb") as stream:
            for chunk in upload.chunks():
                stream.write(chunk)
        try:
            # Force the local MOV/MP4 demuxer. Discard extra tracks and metadata.
            subprocess.run(
                [
                    "ffmpeg",
                    "-nostdin",
                    "-v",
                    "error",
                    "-xerror",
                    "-protocol_whitelist",
                    "file",
                    "-f",
                    "mov",
                    "-i",
                    str(source),
                    "-map",
                    "0:V:0",
                    "-map",
                    "0:a:0?",
                    "-map_metadata",
                    "-1",
                    "-map_chapters",
                    "-1",
                    "-c",
                    "copy",
                    "-movflags",
                    "+faststart",
                    "-fs",
                    str(MAX_VIDEO_BYTES + 1024 * 1024),
                    str(output),
                ],
                check=True,
                capture_output=True,
                timeout=12,
            )
            if output.stat().st_size > MAX_VIDEO_BYTES:
                raise SocialError("Export a smaller video under 64 MB.")
            probe = subprocess.run(
                [
                    "ffprobe",
                    "-v",
                    "error",
                    "-show_entries",
                    "stream=codec_type,codec_name,nb_frames,duration",
                    "-of",
                    "json",
                    str(output),
                ],
                check=True,
                capture_output=True,
                timeout=5,
            )
            streams = json.loads(probe.stdout)["streams"]
            video = streams[0]
            if (
                video["codec_type"] != "video"
                or video["codec_name"] != "h264"
                or any(track["codec_name"] != "aac" for track in streams[1:])
            ):
                raise SocialError(
                    "Export as MP4 with H.264 video and AAC audio or no audio."
                )
            if int(video["nb_frames"]) < 2 or not float(video["duration"]) >= 3:
                raise SocialError("Choose a video at least 3 seconds long.")
            return output.read_bytes()
        except FileNotFoundError as exc:
            raise SocialError(
                "Video processing is unavailable. Contact an administrator."
            ) from exc
        except (
            subprocess.SubprocessError,
            OSError,
            ValueError,
            IndexError,
            KeyError,
        ) as exc:
            raise SocialError(
                "Could not read this video. Export a new H.264 MP4 and try again."
            ) from exc
