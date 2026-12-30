"""Compare four losslessly rotated views of one upright, single-face test clip."""
from pathlib import Path
import subprocess
import sys

import numpy as np
from PIL import Image


def run(video, work):
    replay = Path(__file__).resolve().parents[1] / "build" / "track_replay"
    work.mkdir(parents=True, exist_ok=False)
    # Angles are the clockwise *correction*, opposite the rotation baked into each clip.
    for angle, transform in [(0, "null"), (90, "transpose=cclock"),
                             (270, "transpose=clock"), (180, "hflip,vflip")]:
        prefix = work / str(angle)
        clip = prefix.with_suffix(".mp4")
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-n", "-i", video,
                        "-an", "-frames:v", "125", "-vf", "scale=540:960:flags=lanczos," + transform,
                        "-pix_fmt", "yuv420p", "-c:v", "libx264", "-preset", "veryfast",
                        "-crf", "0", clip], check=True)
        subprocess.run([replay, clip, prefix, "--fast", "--rotation", str(angle),
                        "--check-output"], check=True)
        rows = np.loadtxt(prefix.with_suffix(".source.csv"), delimiter=",", ndmin=2)
        rows = rows[rows[:, 0] >= 16]
        assert np.array_equal(rows[:, 0], np.arange(16, 126)), "missing or duplicate face"
        assert np.all(rows[:, 4] == 1), "invalid skin model"
        points = rows[:, 5:].reshape(len(rows), 87, 2)
        x, y = points.transpose(2, 0, 1)
        if angle == 90:
            points = np.stack((540 - y, x), axis=-1)
        elif angle == 270:
            points = np.stack((y, 960 - x), axis=-1)
        elif angle == 180:
            points = np.stack((540 - x, 960 - y), axis=-1)
        with Image.open(prefix.with_suffix(".mask.pgm")) as image:
            mask = np.rot90(np.asarray(image), -angle // 90) >= 128
        if angle == 0:
            baseline, person = points, mask
            assert 0.05 < person.mean() < 0.95, "use a clip with a visible background"
            continue
        delta = np.linalg.norm(points - baseline, axis=2)
        overlap = (mask & person).sum() / (mask | person).sum()
        print(f"{angle}° median {np.median(delta):.2f}px, p95 {np.percentile(delta, 95):.2f}px, mask IoU {overlap:.4f}")
        assert np.percentile(delta, 95) < 5, "landmarks do not align"
        assert overlap > 0.95, "segmentation does not align"


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit("usage: test_rotation.py UPRIGHT_PORTRAIT_VIDEO NEW_OUTPUT_DIRECTORY")
    run(Path(sys.argv[1]), Path(sys.argv[2]))
