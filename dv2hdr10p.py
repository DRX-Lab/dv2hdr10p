#!/usr/bin/env python3
"""
dv2hdr10p.py — Dolby Vision XML to HDR10+ Profile B metadata converter

Usage:
  python dv2hdr10p.py convert -i input.xml -o output.json

Overview:
- Converts Dolby Vision DVMD XML metadata into classic HDR10+ Profile B JSON.
- Scene-based Dolby Vision metadata is expanded into per-frame HDR10+ SceneInfo.
- Designed to interoperate with hdr10plus_tool.py (inject / plot).
- No container, codec, or bitstream handling — metadata only.
"""

__version__ = "1.0"

import argparse
import json
import datetime
import xml.etree.ElementTree as ET

# ---------------------------------------------------------------------
# SMPTE ST 2084 (PQ) constants
# ---------------------------------------------------------------------
# These constants define the Perceptual Quantizer (PQ) EOTF as specified
# in SMPTE ST 2084. They are required to convert PQ code values into
# absolute display luminance expressed in cd/m² (nits).
ST2084_Y_MAX = 10000.0
ST2084_M1 = 2610.0 / 16384.0
ST2084_M2 = (2523.0 / 4096.0) * 128.0
ST2084_C1 = 3424.0 / 4096.0
ST2084_C2 = (2413.0 / 4096.0) * 32.0
ST2084_C3 = (2392.0 / 4096.0) * 32.0

# Absolute luminance safety limit (HDR10+ specification upper bound)
MAX_LIMIT = 10000

# Standard HDR10+ luminance distribution percentiles
DIST_INDEX_CLASSIC = [1, 5, 10, 25, 50, 75, 90, 95, 99]


# ---------------------------------------------------------------------
# PQ → absolute luminance conversion
# ---------------------------------------------------------------------
# Converts a PQ-encoded signal value into absolute luminance (nits)
# using the ST 2084 inverse EOTF.
def pq_to_nits(pq_value: float) -> float:
    x = pq_value ** (1.0 / ST2084_M2)
    y = max((x - ST2084_C1) / (ST2084_C2 - ST2084_C3 * x), 0.0)
    return (y ** (1.0 / ST2084_M1)) * ST2084_Y_MAX


# ---------------------------------------------------------------------
# Dolby Vision XML (DVMD) parsing
# ---------------------------------------------------------------------
# Extracts scene-level metadata from Dolby Vision XML:
# - Scene start frame (timeline position)
# - Scene duration (frame count)
# - Average luminance (PQ)
# - Peak luminance (PQ)
#
# Multiple known XML layouts are supported to account for differences
# between Dolby tools and third-party exports.
def process_dolbyvision_xml(path: str):
    print("Parsing XML metadata...")

    # Dolby Vision metadata namespace
    ns = {"d": "http://www.dolby.com/schemas/dvmd/4_0_2"}
    tree = ET.parse(path)
    root = tree.getroot()

    # Attempt known Shot node paths
    shots = root.findall(".//d:Shot", ns)
    if not shots:
        shots = root.findall(".//Shot")
    if not shots:
        shots = root.findall(".//d:Outputs/d:Output/d:Video/d:Track/d:Shot", ns)
        if not shots:
            shots = root.findall(".//Outputs/Output/Video/Track/Shot")

    if not shots:
        raise ValueError("No <Shot> nodes found in the XML.")

    scenes = []

    # Each Shot corresponds to a Dolby Vision scene
    for i, shot in enumerate(shots):
        is_d_namespaced = (shots == root.findall(".//d:Shot", ns))
        record = shot.find(".//d:Record", ns) if is_d_namespaced else shot.find(".//Record")
        if record is None:
            continue

        # Scene entry point in the original video timeline
        start_frame = int(
            record.findtext("d:In", default=str(i), namespaces=ns)
            if is_d_namespaced
            else record.findtext("In", default=str(i))
        )

        # Scene duration in frames
        duration = int(
            record.findtext("d:Duration", default="1", namespaces=ns)
            if is_d_namespaced
            else record.findtext("Duration", default="1")
        )
        duration = max(1, duration)

        # Locate Level 1 Dolby dynamic metadata (ImageCharacter)
        level1 = shot.find(".//DolbyEDR[@level='1']/ImageCharacter")
        if level1 is None:
            level1 = shot.find(".//PluginNode/DVDynamicData/Level1[@level='1']/ImageCharacter")
        if level1 is None:
            level1 = shot.find(".//d:PluginNode/d:DVDynamicData/d:Level1[@level='1']/d:ImageCharacter", ns)
            if level1 is None:
                level1 = shot.find(".//PluginNode/DVDynamicData/Level1[@level='1']/ImageCharacter")

        if level1 is None or not (level1.text or "").strip():
            continue

        # Parse PQ average and peak luminance values
        parts = level1.text.strip().replace(",", " ").split()
        if len(parts) < 3:
            continue

        pq_avg = float(parts[1])
        pq_peak = float(parts[2])

        # Convert PQ values to absolute luminance
        avg_nits = round(pq_to_nits(pq_avg), 2)
        peak_nits = round(pq_to_nits(pq_peak), 2)

        scenes.append({
            "id": i,
            "frame_index": int(start_frame),
            "duration": int(duration),
            "avg_nits": float(avg_nits),
            "peak_nits": float(peak_nits),
        })

    # Ensure strict chronological ordering
    scenes.sort(key=lambda s: s["frame_index"])
    return scenes


# ---------------------------------------------------------------------
# HDR10+ Bezier curve anchor generation
# ---------------------------------------------------------------------
# Computes a global Bezier anchor set based on the observed scene
# luminance range. Anchors are shared across all frames.
def generate_dynamic_anchors(scenes, num_anchors=9):
    min_value = min(scene["avg_nits"] for scene in scenes)
    max_value = max(scene["avg_nits"] for scene in scenes)
    anchors = [
        int(round(min_value + (max_value - min_value) * i / (num_anchors - 1)))
        for i in range(num_anchors)
    ]
    return anchors


# ---------------------------------------------------------------------
# Value clamping helper
# ---------------------------------------------------------------------
# Ensures all luminance-derived values remain within HDR10+ limits.
def apply_limits(value, limit=MAX_LIMIT):
    return min(int(value), int(limit))


# ---------------------------------------------------------------------
# HDR10+ Profile B JSON generation
# ---------------------------------------------------------------------
# Expands scene-based Dolby Vision metadata into per-frame HDR10+
# SceneInfo entries, generating a classic HDR10+ JSON structure.
def generate_hdr10plus_json(scenes):
    print("Generating metadata: Profile B (HDR10+)...")

    timestamp = datetime.datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")

    scene_info = []
    cumulative_frame = 0

    anchors = generate_dynamic_anchors(scenes, num_anchors=9)
    knee_x = 50
    knee_y = 75
    dist_index = list(DIST_INDEX_CLASSIC)

    # SceneInfoSummary arrays
    summary_first = []
    summary_len = []

    for scene in scenes:
        avg_int = int(round(scene["avg_nits"] * 10))
        peak_int = int(round(scene["peak_nits"] * 10))
        scene_id = int(scene["id"])

        # Luminance distribution values (0.1 nit units)
        dist_values = [
            int(avg_int * 0.01),
            int(avg_int * 0.3),
            int(avg_int * 0.5),
            int(avg_int * 0.7),
            int(avg_int * 1.0),
            int(avg_int * 1.2),
            int(avg_int * 1.4),
            int(avg_int * 1.6),
            peak_int
        ]

        # Maximum RGB channel luminance (MaxSCL)
        max_scl = [
            apply_limits(int(peak_int * 0.35)),
            apply_limits(int(peak_int * 0.33)),
            apply_limits(int(peak_int * 0.30))
        ]
        peak_int = apply_limits(peak_int)

        summary_first.append(int(cumulative_frame))
        summary_len.append(int(scene["duration"]))

        # Emit per-frame SceneInfo entries
        for f in range(int(scene["duration"])):
            frame_index = int(scene["frame_index"]) + f
            sequence_frame_index = int(cumulative_frame + f)

            scene_info.append({
                "BezierCurveData": {
                    "Anchors": anchors,
                    "KneePointX": knee_x,
                    "KneePointY": knee_y
                },
                "DateTimeMetadataGenerated": timestamp,
                "LuminanceParameters": {
                    "AverageRGB": avg_int,
                    "LuminanceDistributions": {
                        "DistributionIndex": dist_index,
                        "DistributionValues": dist_values
                    },
                    "MaxScl": max_scl
                },
                "NumberOfWindows": 1,
                "SceneFrameIndex": int(f),
                "TargetedSystemDisplayMaximumLuminance": peak_int,
                "SceneId": scene_id,
                "SequenceFrameIndex": sequence_frame_index,
                "FrameIndex": frame_index  # reference only (not used by hdr10plus_tool)
            })

        cumulative_frame += int(scene["duration"])

    hdr10plus_data = {
        "JSONInfo": {
            "DateTimeJSONLastModified": timestamp,
            "HDR10plusProfile": "B",
            "Version": "1.0"
        },
        "SceneInfo": scene_info,
        "SceneInfoSummary": {
            "SceneFirstFrameIndex": summary_first,
            "SceneFrameNumbers": summary_len
        },
        "TitleInfo": {
            "AlternateVersion": "Theatrical",
            "Title": "Timeline 1"
        },
        "ToolInfo": {
            "Tool": "dv2hdr10p",
            "Version": __version__
        }
    }

    print(f"Generated metadata for {len(scene_info)} frames")
    return hdr10plus_data


# ---------------------------------------------------------------------
# JSON output helper
# ---------------------------------------------------------------------
def save_json(data, path: str):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    print("Done.")


# ---------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="dv2hdr10p.py",
        description="Convert Dolby Vision XML to HDR10+ Profile B JSON"
    )

    p.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}"
    )

    sub = p.add_subparsers(dest="cmd", required=True)

    p_conv = sub.add_parser("convert", help="Convert Dolby Vision XML to HDR10+ JSON")
    p_conv.add_argument("-i", "--input", required=True, help="Input Dolby Vision XML")
    p_conv.add_argument("-o", "--output", required=True, help="Output HDR10+ JSON")

    return p


def main() -> None:
    args = build_parser().parse_args()

    if args.cmd == "convert":
        scenes = process_dolbyvision_xml(args.input)
        data = generate_hdr10plus_json(scenes)
        save_json(data, args.output)
    else:
        raise SystemExit(2)


if __name__ == "__main__":
    main()