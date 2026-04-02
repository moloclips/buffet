#!/usr/bin/env python3

import argparse
import json
import math
import shutil
import subprocess
import sys
from pathlib import Path


DEFAULT_SHORTS_DIR = Path("/Volumes/Mac-Windows/Moloclips/Shorts")


def run(cmd):
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(
            f"Command failed ({result.returncode}): {' '.join(cmd)}\n"
            f"stdout:\n{result.stdout}\n\nstderr:\n{result.stderr}"
        )
    return result


def ffmpeg_exists(name):
    path = shutil.which(name)
    if not path:
        raise RuntimeError(f"Required executable not found on PATH: {name}")
    return path


def newest_media_file(shorts_dir: Path) -> Path:
    candidates = [
        p for p in shorts_dir.iterdir()
        if p.is_file() and p.suffix.lower() in {".mp4", ".mov"} and not p.name.startswith("._")
    ]
    if not candidates:
        raise RuntimeError(f"No .mp4 or .mov files found in {shorts_dir}")
    return max(candidates, key=lambda p: p.stat().st_mtime)


def measure_loudness(path: Path, target_i: float, target_tp: float, target_lra: float) -> dict:
    cmd = [
        "ffmpeg",
        "-hide_banner",
        "-i",
        str(path),
        "-af",
        f"loudnorm=I={target_i}:TP={target_tp}:LRA={target_lra}:print_format=json",
        "-f",
        "null",
        "-",
    ]
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(
            f"Measurement pass failed for {path}\nstdout:\n{result.stdout}\n\nstderr:\n{result.stderr}"
        )

    stderr = result.stderr
    start = stderr.rfind("{")
    end = stderr.rfind("}")
    if start == -1 or end == -1 or end <= start:
        raise RuntimeError(f"Could not parse loudnorm JSON from ffmpeg output:\n{stderr}")
    return json.loads(stderr[start:end + 1])


def build_audio_filter(measurement: dict, target_i: float, target_tp: float, target_lra: float, speech_mode: bool) -> str:
    stages = []
    if speech_mode:
        # Conservative cleanup and leveling before loudnorm for speech-heavy Shorts.
        stages.extend([
            "highpass=f=70",
            "acompressor=threshold=0.12:ratio=2:attack=20:release=150:makeup=1",
        ])
    stages.append(
        "loudnorm="
        f"I={target_i}:"
        f"TP={target_tp}:"
        f"LRA={target_lra}:"
        f"measured_I={measurement['input_i']}:"
        f"measured_TP={measurement['input_tp']}:"
        f"measured_LRA={measurement['input_lra']}:"
        f"measured_thresh={measurement['input_thresh']}:"
        f"offset={measurement['target_offset']}:"
        "linear=true:"
        "print_format=summary"
    )
    if speech_mode:
        stages.append(f"alimiter=limit={db_to_linear(target_tp)}")
    return ",".join(stages)


def db_to_linear(db_value: float) -> float:
    return math.pow(10.0, db_value / 20.0)


def normalize_audio(
    input_path: Path,
    output_path: Path,
    measurement: dict,
    target_i: float,
    target_tp: float,
    target_lra: float,
    speech_mode: bool,
) -> str:
    filter_args = build_audio_filter(
        measurement=measurement,
        target_i=target_i,
        target_tp=target_tp,
        target_lra=target_lra,
        speech_mode=speech_mode,
    )
    cmd = [
        "ffmpeg",
        "-y",
        "-i",
        str(input_path),
        "-c:v",
        "copy",
        "-map",
        "0:v:0",
        "-map",
        "0:a:0",
        "-c:s",
        "copy",
        "-map_metadata",
        "0",
        "-map_chapters",
        "0",
        "-af",
        filter_args,
        "-c:a",
        "aac",
        "-b:a",
        "320k",
        str(output_path),
    ]
    return run(cmd).stderr


def maybe_warn(label: str, measurement: dict) -> list[str]:
    warnings = []
    input_i = float(measurement["input_i"])
    input_tp = float(measurement["input_tp"])
    input_lra = float(measurement["input_lra"])

    if input_tp > -0.2:
        warnings.append(f"{label}: true peak is already very hot ({input_tp:.2f} dBTP).")
    if input_i < -24:
        warnings.append(f"{label}: integrated loudness is very low ({input_i:.2f} LUFS).")
    if input_lra > 10:
        warnings.append(f"{label}: loudness range is very wide ({input_lra:.2f} LU); plain loudnorm may sound uneven.")
    return warnings


def build_parser():
    parser = argparse.ArgumentParser(
        description="Two-pass loudness normalization for Shorts exports."
    )
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--latest", action="store_true", help="Process the newest media file in Shorts.")
    group.add_argument("--file", type=Path, help="Process a specific .mp4/.mov file.")
    parser.add_argument(
        "--shorts-dir",
        type=Path,
        default=DEFAULT_SHORTS_DIR,
        help=f"Directory for --latest. Default: {DEFAULT_SHORTS_DIR}",
    )
    parser.add_argument("--target-i", type=float, default=-14.0, help="Integrated LUFS target.")
    parser.add_argument("--target-tp", type=float, default=-1.5, help="True peak target in dBTP.")
    parser.add_argument("--target-lra", type=float, default=11.0, help="Loudness range target.")
    parser.add_argument(
        "--speech",
        action="store_true",
        help="Apply conservative speech-oriented cleanup before loudnorm.",
    )
    parser.add_argument(
        "--measure-only",
        action="store_true",
        help="Only print current loudness stats and warnings; do not write output.",
    )
    parser.add_argument(
        "--in-place",
        action="store_true",
        help="Replace the input file after writing a temporary mastered file.",
    )
    parser.add_argument(
        "--suffix",
        default=".mastered",
        help="Suffix for non-in-place output files. Default: .mastered",
    )
    return parser


def main():
    parser = build_parser()
    args = parser.parse_args()

    ffmpeg_exists("ffmpeg")
    ffmpeg_exists("ffprobe")

    if args.file:
        input_path = args.file
    elif args.latest:
        input_path = newest_media_file(args.shorts_dir)
    else:
        input_path = newest_media_file(args.shorts_dir)

    if not input_path.exists():
        raise RuntimeError(f"Input file does not exist: {input_path}")

    if args.in_place:
        output_path = input_path.with_name(f"{input_path.stem}.tmp{input_path.suffix}")
    else:
        output_path = input_path.with_name(f"{input_path.stem}{args.suffix}{input_path.suffix}")

    measurement = measure_loudness(input_path, args.target_i, args.target_tp, args.target_lra)
    input_warnings = maybe_warn("Input", measurement)

    print(f"Input: {input_path}")
    print(
        "Measured input: "
        f"I={measurement['input_i']} LUFS, "
        f"TP={measurement['input_tp']} dBTP, "
        f"LRA={measurement['input_lra']} LU"
    )
    if input_warnings:
        print("\nWarnings:")
        for warning in input_warnings:
            print(f"- {warning}")

    if args.measure_only:
        return

    normalize_log = normalize_audio(
        input_path=input_path,
        output_path=output_path,
        measurement=measurement,
        target_i=args.target_i,
        target_tp=args.target_tp,
        target_lra=args.target_lra,
        speech_mode=args.speech,
    )

    if args.in_place:
        output_path.replace(input_path)
        final_path = input_path
    else:
        final_path = output_path

    print(f"Output: {final_path}")
    final_measurement = measure_loudness(final_path, args.target_i, args.target_tp, args.target_lra)
    final_warnings = maybe_warn("Output", final_measurement)

    print(
        "Measured output: "
        f"I={final_measurement['input_i']} LUFS, "
        f"TP={final_measurement['input_tp']} dBTP, "
        f"LRA={final_measurement['input_lra']} LU"
    )
    if final_warnings:
        print("\nPost-pass warnings:")
        for warning in final_warnings:
            print(f"- {warning}")
    print("\nSecond-pass ffmpeg summary:\n")
    print(normalize_log)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(1)
