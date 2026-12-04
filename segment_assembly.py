"""Assemble saved segments on the video timeline without re-encoding video."""
from __future__ import annotations

import subprocess
import tempfile
from fractions import Fraction
from pathlib import Path


def assemble_segments(executable: str, paths: list[Path], destination: Path) -> None:
    import av

    segments = []
    for path in paths:
        with av.open(str(path)) as container:
            video = container.streams.video[0]
            duration = video.duration * video.time_base if video.duration and video.time_base else None
            if not duration and video.average_rate:
                # Some containers omit stream duration even for constant-rate video.
                duration = Fraction(sum(1 for _ in container.decode(video)), video.average_rate)
            if not duration or duration <= 0:
                raise ValueError(f"无法确认片段的视频时长：{path.name}")
            audio_rate = container.streams.audio[0].rate if container.streams.audio else None
            segments.append((duration, audio_rate))

    with tempfile.NamedTemporaryFile(
        "w", suffix=".txt", encoding="utf-8", delete=False, dir=destination.parent
    ) as handle:
        list_path = Path(handle.name)
        for path, (duration, _) in zip(paths, segments):
            escaped = path.as_posix().replace("'", "'\\''")
            handle.write(f"file '{escaped}'\nduration {float(duration):.9f}\n")

    try:
        command = [
            executable, "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
            "-f", "concat", "-safe", "0", "-i", str(list_path),
        ]
        audio_rates = {rate for _, rate in segments if rate}
        audio_options = []
        if audio_rates:
            rate = next(iter(audio_rates)) if len(audio_rates) == 1 else 48000
            filters, labels = [], []
            elapsed, previous_sample, input_index = 0, 0, 0
            for index, (duration, source_rate) in enumerate(segments):
                elapsed += duration
                end_sample = round(elapsed * rate)
                sample_count = end_sample - previous_sample
                previous_sample = end_sample
                if source_rate:
                    input_index += 1
                    command.extend(["-i", str(paths[index])])
                    source = (
                        f"[{input_index}:a:0]aresample={rate}:async=1:first_pts=0,"
                        "aformat=channel_layouts=stereo,"
                        f"apad=whole_len={sample_count},"
                    )
                else:
                    source = f"anullsrc=r={rate}:cl=stereo,"
                label = f"[audio{index}]"
                filters.append(f"{source}atrim=end_sample={sample_count},asetpts=N/SR/TB{label}")
                labels.append(label)
            filters.append(f"{''.join(labels)}concat=n={len(labels)}:v=0:a=1[audio]")
            audio_options = [
                "-filter_complex", ";".join(filters), "-map", "[audio]",
                "-c:a", "aac", "-b:a", "192k",
            ]

        process = subprocess.run(
            command + ["-map", "0:v:0", "-c:v", "copy"] + audio_options
            + ["-movflags", "+faststart", str(destination)],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=600, check=False,
        )
        if process.returncode != 0 or not destination.is_file():
            detail = (process.stderr or process.stdout or "FFmpeg 串联失败").strip()
            raise RuntimeError(detail[-1000:])
    except (OSError, RuntimeError, subprocess.SubprocessError):
        destination.unlink(missing_ok=True)
        raise
    finally:
        list_path.unlink(missing_ok=True)
