#!/usr/bin/env python3
"""Extract video frames and build point tracks using bitmap clustering."""

from __future__ import annotations

import argparse
import json
import subprocess
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np


@dataclass
class Cluster:
    pixels: np.ndarray  # shape: (N, 2) with [y, x]
    area_px: int
    sum_value: int
    centroid_x: float
    centroid_y: float


@dataclass
class SplitCandidate:
    parent_index: int
    score: float
    parent_sum: int
    left: Cluster
    right: Cluster


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Extract video frames and track white-dot positions over time with bitmap clustering."
    )
    parser.add_argument(
        "--video",
        default="walking-man/video/ManWalkingRight.mp4",
        help="Input MP4 path.",
    )
    parser.add_argument(
        "--fps",
        type=float,
        default=100.0,
        help="Output frame rate for extraction and timestamps.",
    )
    parser.add_argument(
        "--image-dir",
        default="walking-man-bitmap/image",
        help="Directory for extracted frame PNGs.",
    )
    parser.add_argument(
        "--output-json",
        default="walking-man-bitmap/position.json",
        help="Output JSON path for tracked positions.",
    )
    parser.add_argument(
        "--expected-points",
        type=int,
        default=19,
        help="Expected number of white dots in each frame.",
    )
    parser.add_argument(
        "--threshold",
        type=int,
        default=200,
        help="Grayscale threshold used for white-dot detection.",
    )
    parser.add_argument(
        "--min-area",
        type=float,
        default=2.0,
        help="Minimum component area (in lit pixels) for dot filtering.",
    )
    parser.add_argument(
        "--max-area",
        type=float,
        default=40.0,
        help="Maximum component area (in lit pixels) for dot filtering.",
    )
    parser.add_argument(
        "--connectivity",
        type=int,
        choices=[4, 8],
        default=8,
        help="Pixel adjacency used for connected-component clustering.",
    )
    parser.add_argument(
        "--split-significance-ratios",
        default="1.55,1.42,1.30,0.0",
        help=(
            "Comma-separated staged significance thresholds for candidate merged clusters, "
            "evaluated as cluster_sum / median_cluster_sum."
        ),
    )
    parser.add_argument(
        "--split-min-balance-ratio",
        type=float,
        default=0.34,
        help="Minimum size ratio min(n1,n2)/max(n1,n2) for accepted split.",
    )
    parser.add_argument(
        "--split-max-circle-score",
        type=float,
        default=1.15,
        help="Maximum circle score std(radius)/mean(radius) for each split component.",
    )
    parser.add_argument(
        "--split-min-center-distance",
        type=float,
        default=0.9,
        help="Minimum centroid distance between split components.",
    )
    parser.add_argument(
        "--split-kmeans-iterations",
        type=int,
        default=15,
        help="Maximum k-means iterations for two-way merged-cluster splitting.",
    )
    parser.add_argument(
        "--force-fill-expected",
        action=argparse.BooleanOptionalAction,
        default=True,
        help=(
            "If enabled, keep applying staged split thresholds until expected points are reached "
            "or no valid split remains. Disable for strict first-stage behavior."
        ),
    )
    parser.add_argument(
        "--min-loop-seconds",
        type=float,
        default=0.6,
        help="Minimum loop duration to consider during loop detection.",
    )
    parser.add_argument(
        "--max-loop-seconds",
        type=float,
        default=2.0,
        help="Maximum loop duration to consider during loop detection.",
    )
    parser.add_argument(
        "--loop-score-ratio",
        type=float,
        default=1.04,
        help="Pick the shortest loop whose score is within this ratio of the best score.",
    )
    parser.add_argument(
        "--loop-velocity-weight",
        type=float,
        default=0.6,
        help="Weight of boundary-velocity continuity in loop scoring.",
    )
    return parser.parse_args()


def parse_split_significance_ratios(raw: str) -> list[float]:
    parts = [part.strip() for part in raw.split(",") if part.strip()]
    if not parts:
        raise ValueError("--split-significance-ratios must include at least one number.")

    ratios: list[float] = []
    for part in parts:
        value = float(part)
        if value < 0:
            raise ValueError(
                "--split-significance-ratios values must be non-negative."
            )
        ratios.append(value)
    return ratios


def run_ffmpeg_extract(video: Path, fps: float, image_dir: Path) -> None:
    image_dir.mkdir(parents=True, exist_ok=True)
    for stale in image_dir.glob("frame_*.png"):
        stale.unlink()

    output_pattern = image_dir / "frame_%04d.png"
    cmd = [
        "ffmpeg",
        "-y",
        "-loglevel",
        "error",
        "-i",
        str(video),
        "-vf",
        f"fps={fps}",
        str(output_pattern),
    ]
    subprocess.run(cmd, check=True)


def load_gray_frame(frame_path: Path) -> np.ndarray:
    gray = cv2.imread(str(frame_path), cv2.IMREAD_GRAYSCALE)
    if gray is None:
        raise RuntimeError(f"Unable to read frame: {frame_path}")
    return gray


def threshold_to_binary(gray: np.ndarray, threshold: int) -> np.ndarray:
    return np.where(gray >= threshold, 255, 0).astype(np.uint8)


def cluster_from_pixels(pixels: np.ndarray) -> Cluster:
    if pixels.size == 0:
        raise ValueError("Cannot build a cluster from an empty pixel set.")

    area_px = int(pixels.shape[0])
    centroid = pixels.astype(np.float32).mean(axis=0)
    centroid_y = float(centroid[0])
    centroid_x = float(centroid[1])
    return Cluster(
        pixels=pixels,
        area_px=area_px,
        sum_value=255 * area_px,
        centroid_x=centroid_x,
        centroid_y=centroid_y,
    )


def connected_components(binary: np.ndarray, connectivity: int) -> list[Cluster]:
    if connectivity == 4:
        neighbors = [(-1, 0), (1, 0), (0, -1), (0, 1)]
    else:
        neighbors = [
            (-1, -1),
            (-1, 0),
            (-1, 1),
            (0, -1),
            (0, 1),
            (1, -1),
            (1, 0),
            (1, 1),
        ]

    height, width = binary.shape
    visited = np.zeros((height, width), dtype=bool)
    clusters: list[Cluster] = []

    for y in range(height):
        for x in range(width):
            if binary[y, x] != 255 or visited[y, x]:
                continue

            stack = [(y, x)]
            visited[y, x] = True
            pixels: list[tuple[int, int]] = []

            while stack:
                cy, cx = stack.pop()
                pixels.append((cy, cx))

                for dy, dx in neighbors:
                    ny = cy + dy
                    nx = cx + dx
                    if ny < 0 or ny >= height or nx < 0 or nx >= width:
                        continue
                    if visited[ny, nx] or binary[ny, nx] != 255:
                        continue
                    visited[ny, nx] = True
                    stack.append((ny, nx))

            pixel_array = np.array(pixels, dtype=np.int32)
            clusters.append(cluster_from_pixels(pixel_array))

    return clusters


def circle_score(pixels: np.ndarray) -> float:
    points = pixels.astype(np.float32)
    center = points.mean(axis=0)
    distances = np.linalg.norm(points - center, axis=1)
    mean_radius = float(distances.mean())
    if mean_radius <= 1e-8:
        return float("inf")
    return float(distances.std() / mean_radius)


def split_cluster_two_means(
    pixels: np.ndarray, max_iterations: int
) -> tuple[np.ndarray, np.ndarray] | None:
    point_count = pixels.shape[0]
    if point_count < 4:
        return None

    points = pixels.astype(np.float32)
    deltas = points[:, np.newaxis, :] - points[np.newaxis, :, :]
    sq_distances = np.sum(deltas * deltas, axis=2)
    start_a, start_b = np.unravel_index(int(np.argmax(sq_distances)), sq_distances.shape)

    center_a = points[start_a].copy()
    center_b = points[start_b].copy()
    if np.allclose(center_a, center_b):
        return None

    labels = np.zeros(point_count, dtype=np.int8)
    for _ in range(max(1, max_iterations)):
        dist_a = np.sum((points - center_a) ** 2, axis=1)
        dist_b = np.sum((points - center_b) ** 2, axis=1)
        next_labels = (dist_b < dist_a).astype(np.int8)

        if np.all(next_labels == 0) or np.all(next_labels == 1):
            axis = center_b - center_a
            axis_norm = float(np.linalg.norm(axis))
            if axis_norm <= 1e-8:
                return None
            projections = points @ axis
            order = np.argsort(projections)
            next_labels = np.zeros(point_count, dtype=np.int8)
            next_labels[order[point_count // 2 :]] = 1

        labels = next_labels
        group_a = points[labels == 0]
        group_b = points[labels == 1]
        if group_a.size == 0 or group_b.size == 0:
            return None

        next_center_a = group_a.mean(axis=0)
        next_center_b = group_b.mean(axis=0)
        if np.allclose(next_center_a, center_a) and np.allclose(next_center_b, center_b):
            break

        center_a = next_center_a
        center_b = next_center_b

    pixels_a = pixels[labels == 0]
    pixels_b = pixels[labels == 1]
    if pixels_a.shape[0] == 0 or pixels_b.shape[0] == 0:
        return None

    return pixels_a, pixels_b


def generate_split_candidates(
    clusters: list[Cluster],
    significance_ratio: float,
    split_min_balance_ratio: float,
    split_max_circle_score: float,
    split_min_center_distance: float,
    split_kmeans_iterations: int,
) -> list[SplitCandidate]:
    if not clusters:
        return []

    sums = np.array([cluster.sum_value for cluster in clusters], dtype=np.float32)
    median_sum = float(np.median(sums))
    if median_sum <= 0:
        return []

    candidates: list[SplitCandidate] = []
    for index, cluster in enumerate(clusters):
        if cluster.area_px < 4:
            continue

        if (cluster.sum_value / median_sum) < significance_ratio:
            continue

        split_pixels = split_cluster_two_means(
            cluster.pixels, max_iterations=split_kmeans_iterations
        )
        if split_pixels is None:
            continue

        left_pixels, right_pixels = split_pixels
        left = cluster_from_pixels(left_pixels)
        right = cluster_from_pixels(right_pixels)

        min_area = min(left.area_px, right.area_px)
        max_area = max(left.area_px, right.area_px)
        balance_ratio = float(min_area / max_area)
        if balance_ratio < split_min_balance_ratio:
            continue

        left_circle = circle_score(left.pixels)
        right_circle = circle_score(right.pixels)
        if max(left_circle, right_circle) > split_max_circle_score:
            continue

        center_distance = float(
            np.linalg.norm(
                np.array([left.centroid_x, left.centroid_y], dtype=np.float32)
                - np.array([right.centroid_x, right.centroid_y], dtype=np.float32)
            )
        )
        if center_distance < split_min_center_distance:
            continue

        imbalance = float(abs(left.area_px - right.area_px) / (left.area_px + right.area_px))
        score = (
            center_distance
            - (2.0 * imbalance)
            - (left_circle + right_circle)
            + (0.15 * cluster.area_px)
        )
        candidates.append(
            SplitCandidate(
                parent_index=index,
                score=score,
                parent_sum=cluster.sum_value,
                left=left,
                right=right,
            )
        )

    return candidates


def split_clusters_to_expected(
    clusters: list[Cluster],
    expected_points: int,
    significance_ratios: list[float],
    split_min_balance_ratio: float,
    split_max_circle_score: float,
    split_min_center_distance: float,
    split_kmeans_iterations: int,
    force_fill_expected: bool,
    frame_index: int,
) -> list[Cluster]:
    if len(clusters) > expected_points:
        raise RuntimeError(
            f"Frame {frame_index} produced {len(clusters)} filtered clusters "
            f"(expected {expected_points}). Adjust threshold/min-area/max-area."
        )

    if len(clusters) == expected_points:
        return clusters

    ratios_to_try = significance_ratios if force_fill_expected else significance_ratios[:1]
    working = list(clusters)

    while len(working) < expected_points:
        best_candidate: SplitCandidate | None = None

        for ratio in ratios_to_try:
            candidates = generate_split_candidates(
                clusters=working,
                significance_ratio=ratio,
                split_min_balance_ratio=split_min_balance_ratio,
                split_max_circle_score=split_max_circle_score,
                split_min_center_distance=split_min_center_distance,
                split_kmeans_iterations=split_kmeans_iterations,
            )
            if not candidates:
                continue

            stage_best = max(candidates, key=lambda c: (c.score, c.parent_sum))
            best_candidate = stage_best
            break

        if best_candidate is None:
            break

        working.pop(best_candidate.parent_index)
        working.append(best_candidate.left)
        working.append(best_candidate.right)

    if len(working) != expected_points:
        raise RuntimeError(
            f"Frame {frame_index} could not reach {expected_points} points after split logic; "
            f"resolved {len(working)} clusters."
        )

    return working


def detect_centroids_bitmap(
    gray: np.ndarray,
    frame_index: int,
    expected_points: int,
    threshold: int,
    min_area: float,
    max_area: float,
    connectivity: int,
    significance_ratios: list[float],
    split_min_balance_ratio: float,
    split_max_circle_score: float,
    split_min_center_distance: float,
    split_kmeans_iterations: int,
    force_fill_expected: bool,
) -> np.ndarray:
    binary = threshold_to_binary(gray, threshold)
    clusters = connected_components(binary, connectivity=connectivity)

    filtered = [
        cluster
        for cluster in clusters
        if min_area <= cluster.area_px <= max_area
    ]

    resolved = split_clusters_to_expected(
        clusters=filtered,
        expected_points=expected_points,
        significance_ratios=significance_ratios,
        split_min_balance_ratio=split_min_balance_ratio,
        split_max_circle_score=split_max_circle_score,
        split_min_center_distance=split_min_center_distance,
        split_kmeans_iterations=split_kmeans_iterations,
        force_fill_expected=force_fill_expected,
        frame_index=frame_index,
    )

    points = np.array(
        [[cluster.centroid_x, cluster.centroid_y] for cluster in resolved],
        dtype=np.float32,
    )
    return points


def sort_initial_points(points: np.ndarray) -> np.ndarray:
    order = np.lexsort((points[:, 1], points[:, 0]))
    return points[order]


def greedy_partial_assignments(
    predicted: np.ndarray, detected: np.ndarray
) -> list[tuple[int, int]]:
    row_count = predicted.shape[0]
    col_count = detected.shape[0]
    if col_count == 0:
        return []

    distances = np.linalg.norm(
        predicted[:, np.newaxis, :] - detected[np.newaxis, :, :], axis=2
    )
    flat_order = np.argsort(distances, axis=None)

    max_pairs = min(row_count, col_count)
    used_rows: set[int] = set()
    used_cols: set[int] = set()
    assignments: list[tuple[int, int]] = []

    for flat_index in flat_order:
        row = int(flat_index // col_count)
        col = int(flat_index % col_count)
        if row in used_rows or col in used_cols:
            continue
        assignments.append((row, col))
        used_rows.add(row)
        used_cols.add(col)
        if len(assignments) == max_pairs:
            break

    if len(assignments) != max_pairs:
        raise RuntimeError("Point matching failed to produce a complete assignment.")
    return assignments


def greedy_match_by_distance(predicted: np.ndarray, detected: np.ndarray) -> np.ndarray:
    point_count = predicted.shape[0]
    if detected.shape[0] != point_count:
        raise ValueError(
            f"Cannot match {point_count} predicted points with {detected.shape[0]} detected points."
        )

    assignments = greedy_partial_assignments(predicted, detected)
    matched = np.empty((point_count, 2), dtype=np.float32)
    for row, col in assignments:
        matched[row] = detected[col]
    return matched


def track_points(
    frame_paths: list[Path],
    expected_points: int,
    threshold: int,
    min_area: float,
    max_area: float,
    connectivity: int,
    significance_ratios: list[float],
    split_min_balance_ratio: float,
    split_max_circle_score: float,
    split_min_center_distance: float,
    split_kmeans_iterations: int,
    force_fill_expected: bool,
) -> tuple[list[np.ndarray], int, int]:
    if not frame_paths:
        raise RuntimeError("No frames found after extraction.")

    first_gray = load_gray_frame(frame_paths[0])
    height, width = first_gray.shape

    first_detected = detect_centroids_bitmap(
        gray=first_gray,
        frame_index=0,
        expected_points=expected_points,
        threshold=threshold,
        min_area=min_area,
        max_area=max_area,
        connectivity=connectivity,
        significance_ratios=significance_ratios,
        split_min_balance_ratio=split_min_balance_ratio,
        split_max_circle_score=split_max_circle_score,
        split_min_center_distance=split_min_center_distance,
        split_kmeans_iterations=split_kmeans_iterations,
        force_fill_expected=force_fill_expected,
    )

    if first_detected.shape[0] != expected_points:
        raise RuntimeError(
            "Frame 0 detection count mismatch: "
            f"expected {expected_points}, got {first_detected.shape[0]}."
        )

    current_points = sort_initial_points(first_detected)
    all_positions: list[np.ndarray] = [current_points.copy()]

    prev_prev_points: np.ndarray | None = None
    prev_points = current_points

    for frame_index, frame_path in enumerate(frame_paths[1:], start=1):
        gray = load_gray_frame(frame_path)
        detected = detect_centroids_bitmap(
            gray=gray,
            frame_index=frame_index,
            expected_points=expected_points,
            threshold=threshold,
            min_area=min_area,
            max_area=max_area,
            connectivity=connectivity,
            significance_ratios=significance_ratios,
            split_min_balance_ratio=split_min_balance_ratio,
            split_max_circle_score=split_max_circle_score,
            split_min_center_distance=split_min_center_distance,
            split_kmeans_iterations=split_kmeans_iterations,
            force_fill_expected=force_fill_expected,
        )

        if detected.shape[0] != expected_points:
            raise RuntimeError(
                f"Frame {frame_index} detection produced {detected.shape[0]} points "
                f"(expected {expected_points})."
            )

        if prev_prev_points is None:
            predicted = prev_points
        else:
            predicted = prev_points + (prev_points - prev_prev_points)

        current_points = greedy_match_by_distance(
            predicted.astype(np.float32), detected.astype(np.float32)
        )

        all_positions.append(current_points.copy())
        prev_prev_points = prev_points
        prev_points = current_points

    return all_positions, width, height


def aligned_pose_error(frame_a: np.ndarray, frame_b: np.ndarray) -> tuple[float, np.ndarray]:
    translation = (frame_b - frame_a).mean(axis=0)
    residual = frame_b - (frame_a + translation)
    pose_error = float(np.sqrt(np.mean(np.sum(residual * residual, axis=1))))
    return pose_error, translation


def boundary_velocity_error(
    start: np.ndarray, start_next: np.ndarray, end_prev: np.ndarray, end_curr: np.ndarray
) -> float:
    start_velocity = start_next - start
    end_velocity = end_curr - end_prev
    velocity_residual = end_velocity - start_velocity
    return float(np.sqrt(np.mean(np.sum(velocity_residual * velocity_residual, axis=1))))


def choose_loop_segment(
    all_positions: list[np.ndarray],
    fps: float,
    min_loop_seconds: float,
    max_loop_seconds: float,
    loop_score_ratio: float,
    loop_velocity_weight: float,
) -> dict:
    frame_total = len(all_positions)
    if frame_total < 4:
        return {
            "start_frame": 0,
            "length_frames": frame_total,
            "end_frame_exclusive": frame_total,
            "pose_error": 0.0,
            "velocity_error": 0.0,
            "score": 0.0,
            "translation": {"x": 0.0, "y": 0.0},
        }

    min_lag = max(2, int(round(min_loop_seconds * fps)))
    max_lag = min(frame_total - 2, int(round(max_loop_seconds * fps)))
    if min_lag > max_lag:
        min_lag = max(2, min(frame_total - 2, int(round(0.6 * fps))))
        max_lag = min(frame_total - 2, max(min_lag, int(round(2.0 * fps))))

    frames = np.stack(all_positions).astype(np.float32)
    best_per_lag: list[dict] = []

    for lag in range(min_lag, max_lag + 1):
        max_start = frame_total - lag - 1
        if max_start < 0:
            continue

        best_for_lag: dict | None = None
        for start in range(0, max_start + 1):
            pose_error, translation = aligned_pose_error(
                frames[start], frames[start + lag]
            )
            velocity_error = boundary_velocity_error(
                frames[start],
                frames[start + 1],
                frames[start + lag - 1],
                frames[start + lag],
            )
            score = pose_error + (loop_velocity_weight * velocity_error)
            candidate = {
                "start_frame": int(start),
                "length_frames": int(lag),
                "end_frame_exclusive": int(start + lag),
                "pose_error": float(pose_error),
                "velocity_error": float(velocity_error),
                "score": float(score),
                "translation": {
                    "x": round(float(translation[0]), 6),
                    "y": round(float(translation[1]), 6),
                },
            }
            if best_for_lag is None or candidate["score"] < best_for_lag["score"]:
                best_for_lag = candidate

        if best_for_lag is not None:
            best_per_lag.append(best_for_lag)

    if not best_per_lag:
        return {
            "start_frame": 0,
            "length_frames": frame_total,
            "end_frame_exclusive": frame_total,
            "pose_error": 0.0,
            "velocity_error": 0.0,
            "score": 0.0,
            "translation": {"x": 0.0, "y": 0.0},
        }

    best_score = min(candidate["score"] for candidate in best_per_lag)
    score_limit = best_score * loop_score_ratio
    shortlisted = [
        candidate for candidate in best_per_lag if candidate["score"] <= score_limit
    ]

    if shortlisted:
        selected = min(
            shortlisted,
            key=lambda candidate: (candidate["length_frames"], candidate["score"]),
        )
    else:
        selected = min(best_per_lag, key=lambda candidate: candidate["score"])
    return selected


def build_output(
    all_positions: list[np.ndarray],
    video: Path,
    fps: float,
    width: int,
    height: int,
    point_count: int,
    source_frame_count: int,
    loop: dict,
) -> dict:
    tracks = []
    for point_id in range(point_count):
        entries = []
        for frame_index, frame_points in enumerate(all_positions):
            x, y = frame_points[point_id]
            entries.append(
                {
                    "frame": frame_index,
                    "t": round(frame_index / fps, 6),
                    "x": round(float(x), 4),
                    "y": round(float(y), 4),
                }
            )
        tracks.append({"id": point_id, "positions": entries})

    return {
        "video": str(video),
        "fps": fps,
        "width": width,
        "height": height,
        "frame_count": len(all_positions),
        "source_frame_count": source_frame_count,
        "point_count": point_count,
        "loop": loop,
        "tracks": tracks,
    }


def main() -> None:
    args = parse_args()

    video_path = Path(args.video)
    image_dir = Path(args.image_dir)
    output_json = Path(args.output_json)
    significance_ratios = parse_split_significance_ratios(args.split_significance_ratios)

    if not video_path.exists():
        raise FileNotFoundError(f"Input video not found: {video_path}")
    if args.fps <= 0:
        raise ValueError("--fps must be greater than zero.")
    if args.expected_points <= 0:
        raise ValueError("--expected-points must be greater than zero.")
    if args.threshold < 0 or args.threshold > 255:
        raise ValueError("--threshold must be between 0 and 255.")
    if args.min_area <= 0:
        raise ValueError("--min-area must be greater than zero.")
    if args.max_area <= args.min_area:
        raise ValueError("--max-area must be greater than --min-area.")
    if args.split_min_balance_ratio <= 0 or args.split_min_balance_ratio > 1.0:
        raise ValueError("--split-min-balance-ratio must be in (0, 1].")
    if args.split_max_circle_score <= 0:
        raise ValueError("--split-max-circle-score must be greater than zero.")
    if args.split_min_center_distance <= 0:
        raise ValueError("--split-min-center-distance must be greater than zero.")
    if args.split_kmeans_iterations <= 0:
        raise ValueError("--split-kmeans-iterations must be greater than zero.")
    if args.min_loop_seconds <= 0:
        raise ValueError("--min-loop-seconds must be greater than zero.")
    if args.max_loop_seconds <= args.min_loop_seconds:
        raise ValueError("--max-loop-seconds must be greater than --min-loop-seconds.")
    if args.loop_score_ratio < 1.0:
        raise ValueError("--loop-score-ratio must be >= 1.0.")

    run_ffmpeg_extract(video_path, args.fps, image_dir)

    frame_paths = sorted(image_dir.glob("frame_*.png"))
    if not frame_paths:
        raise RuntimeError("No frames extracted by ffmpeg.")

    all_positions, width, height = track_points(
        frame_paths=frame_paths,
        expected_points=args.expected_points,
        threshold=args.threshold,
        min_area=args.min_area,
        max_area=args.max_area,
        connectivity=args.connectivity,
        significance_ratios=significance_ratios,
        split_min_balance_ratio=args.split_min_balance_ratio,
        split_max_circle_score=args.split_max_circle_score,
        split_min_center_distance=args.split_min_center_distance,
        split_kmeans_iterations=args.split_kmeans_iterations,
        force_fill_expected=args.force_fill_expected,
    )

    loop = choose_loop_segment(
        all_positions=all_positions,
        fps=args.fps,
        min_loop_seconds=args.min_loop_seconds,
        max_loop_seconds=args.max_loop_seconds,
        loop_score_ratio=args.loop_score_ratio,
        loop_velocity_weight=args.loop_velocity_weight,
    )
    loop_start = int(loop["start_frame"])
    loop_length = int(loop["length_frames"])
    loop_positions = all_positions[loop_start : loop_start + loop_length]

    output = build_output(
        all_positions=loop_positions,
        video=video_path,
        fps=args.fps,
        width=width,
        height=height,
        point_count=args.expected_points,
        source_frame_count=len(all_positions),
        loop=loop,
    )

    output_json.parent.mkdir(parents=True, exist_ok=True)
    output_json.write_text(json.dumps(output, indent=2))

    print(
        f"Wrote {output_json} with {output['frame_count']} loop frames "
        f"(from {output['source_frame_count']} source frames), "
        f"{output['point_count']} tracked points, "
        f"loop start={loop['start_frame']}, length={loop['length_frames']}."
    )


if __name__ == "__main__":
    main()
