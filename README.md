# walking-man-bitmap

Bitmap-based white-dot extractor and player for the walking-man stimulus.

This is a parallel pipeline to `walking-man/` and keeps the same `position.json` schema, but uses matrix clustering (not OpenCV contours/optical flow) for dot extraction.

## Files

- `build_positions.py`: frame extraction + dot detection + tracking + loop selection.
- `position.json`: extracted looped tracks (compatible with existing player format).
- `index.html` + `player.js`: D3 player for `position.json`.
- `image/`: extracted frame PNGs.

## Requirements

- Python 3.10+
- `ffmpeg` in PATH
- Python packages: `numpy`, `opencv-python`

## Generate positions

From repo root:

```bash
python3 walking-man-bitmap/build_positions.py
```

Default input/output:

- input video: `walking-man/video/ManWalkingRight.mp4`
- extracted frames: `walking-man-bitmap/image/frame_*.png`
- output tracks: `walking-man-bitmap/position.json`

Useful options:

```bash
python3 walking-man-bitmap/build_positions.py \
  --threshold 200 \
  --expected-points 19 \
  --connectivity 8 \
  --split-significance-ratios 1.55,1.42,1.30,0.0 \
  --force-fill-expected
```

## Play in browser

```bash
cd walking-man-bitmap
python3 -m http.server 8000
```

Open `http://localhost:8000`.

## Brief Extraction Algorithm

Per frame, the script:

1. Loads grayscale image and thresholds it to binary matrix: black `0`, white `255`.
2. Finds connected white clusters by pixel adjacency (4- or 8-neighborhood).
3. Computes each cluster's area, centroid, and `sum_value = 255 * area`.
4. Filters clusters by `min_area..max_area`.
5. If cluster count is below expected (19), repeatedly split likely merged clusters:
   - candidates are large clusters using staged `sum/median_sum` thresholds;
   - split each candidate with 2-means on pixel coordinates (farthest-pair init);
   - accept split only if all constraints pass:
     - balanced size: `min(n1,n2)/max(n1,n2) >= 0.34`
     - circle-like shape: `std(radius)/mean(radius) <= 1.15` for both parts
     - centroids separated: distance `>= 0.9`
   - choose best split by score:
     - `center_distance - 2*imbalance - (circle1 + circle2) + 0.15*parent_area`
6. Fails fast with frame index if it still cannot resolve 19 points.

Across frames, point IDs are tracked by deterministic matching:

- frame 0: sort points by `(x, y)`
- next frames: predict by constant velocity, then greedily assign detected points to predictions by nearest distance

After tracking all frames, loop selection and JSON export match the original pipeline contract.

## Pseudocode

```text
extract_frames(video, fps)
all_positions = []

for frame_idx, frame in frames:
    gray = load_gray(frame)
    binary = where(gray >= threshold, 255, 0)

    clusters = connected_components(binary, connectivity)
    clusters = filter_by_area(clusters, min_area, max_area)

    while len(clusters) < expected_points:
        candidate_splits = []
        for ratio in split_significance_ratios:
            for c in clusters if c.sum_value / median_sum(clusters) >= ratio:
                c1, c2 = two_means_split(c.pixels)
                if balanced(c1, c2) and circle_like(c1, c2) and far_enough(c1, c2):
                    candidate_splits.add((score(c, c1, c2), c, c1, c2))
            if candidate_splits not empty:
                break

        if candidate_splits empty:
            fail("frame cannot reach expected_points")

        replace best candidate parent cluster with its two child clusters

    points = centroids(clusters)

    if frame_idx == 0:
        ordered = sort_by_x_then_y(points)
    else:
        pred = prev if first_step else prev + (prev - prev_prev)
        ordered = greedy_nearest_one_to_one(pred, points)

    all_positions.append(ordered)

loop = choose_loop_segment(all_positions)
write_position_json(looped(all_positions, loop))
```
