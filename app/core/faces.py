"""Finding faces in a photo and telling people apart, on this server.

Two InsightFace models (the buffalo_l pack) run through OpenCV's ONNX runner:
SCRFD-10G finds faces and five landmarks (eyes, nose, mouth corners), and
ArcFace R50 turns each face, straightened to 112x112 by its landmarks, into
512 numbers. Two faces of the same person point the same way: the cosine of
their vectors is high (about 0.4 and up), and strangers are near 0.

The models are not in the repository (misc/face_models.sh fetches them into
{app_dir}/models/, and the Docker image carries its own copy). Without them nothing here runs and People is off; the
rest of the app does not notice. Their weights are for non-commercial use.
"""
from __future__ import annotations

import io
import threading
from dataclasses import dataclass
from pathlib import Path

import numpy as np

DETECTOR = "det_10g.onnx"
RECOGNIZER = "w600k_r50.onnx"
MODEL_FILES = (DETECTOR, RECOGNIZER)

SIZE = 640  # the detector's input, a square
STRIDES = (8, 16, 32)
ANCHORS = 2  # per grid point
SCORE_MIN = 0.5
OVERLAP_MAX = 0.4
FACE_MIN = 24  # pixels, in the photo: smaller faces cannot be told apart

# Where ArcFace expects the five landmarks in its 112x112 input.
TEMPLATE = np.array(
    [[38.2946, 51.6963], [73.5318, 51.5014], [56.0252, 71.7366], [41.5493, 92.3655], [70.7299, 92.2041]], dtype=np.float32,
)


class FacesOff(Exception):
    """The models are not installed, so faces cannot be found."""


@dataclass
class Face:
    # Fractions of the photo, like an edit's box.
    box: dict
    score: float
    # The five landmarks in photo pixels: left eye, right eye, nose, mouth
    # left, mouth right.
    landmarks: list[list[float]]
    # 512 floats, length 1.
    embedding: np.ndarray
    # 0..1: how useful this face is as a likeness (size, sharpness, facing).
    quality: float


# Where the Docker image keeps the models. The app directory is a mounted
# volume there, which would hide anything baked into it, so the image holds
# them at a fixed path of its own.
BUNDLED_DIR = Path("/app/face-models")


def _has_models(folder: Path) -> bool:
    return all((folder / name).is_file() for name in MODEL_FILES)


def models_dir(app_dir: Path) -> Path:
    """The folder the models are read from: {app_dir}/models if they are
    there, else the image's bundled copy. When neither has them the app
    directory's path is returned, so the error names a place to put them."""
    own = app_dir / "models"
    if not _has_models(own) and _has_models(BUNDLED_DIR):
        return BUNDLED_DIR
    return own


def installed(app_dir: Path) -> bool:
    return _has_models(models_dir(app_dir))


class Engine:
    """The two networks, loaded once. OpenCV networks are not safe to share
    between threads, so every call holds the lock; the face queue is one
    thread anyway."""

    def __init__(self, app_dir: Path) -> None:
        if not installed(app_dir):
            raise FacesOff(f"the face models are not in {models_dir(app_dir)}; run misc/face_models.sh")
        import cv2

        folder = models_dir(app_dir)
        self._cv2 = cv2
        self._detector = cv2.dnn.readNetFromONNX(str(folder / DETECTOR))
        self._recognizer = cv2.dnn.readNetFromONNX(str(folder / RECOGNIZER))
        self._outputs = self._detector.getUnconnectedOutLayersNames()
        self._lock = threading.Lock()

    def faces(self, data: bytes) -> list[Face]:
        """Every face found in an image file's bytes, biggest first."""
        picture = decode(data)
        with self._lock:
            found = self._detect(picture)
            return sorted((self._describe(picture, *each) for each in found), key=lambda face: -face.box["w"] * face.box["h"])

    def scan(self, data: bytes) -> list[dict]:
        """Every face in an image file, as app/models/people.add_faces takes
        them: with a small JPEG crop and a smile measure."""
        picture = decode(data)
        with self._lock:
            found = [self._describe(picture, *each) for each in self._detect(picture)]
        return [
            {
                "box": face.box, "landmarks": face.landmarks, "score": face.score, "quality": face.quality,
                "embedding": face.embedding, "crop": crop_jpeg(picture, face.box), "smile": smile(face.landmarks),
            }
            for face in found
        ]

    def embed_crop(self, data: bytes) -> Face | None:
        """The main face in an image, for scoring an AI result's box."""
        found = self.faces(data)
        return found[0] if found else None

    def _detect(self, picture: np.ndarray) -> list[tuple[np.ndarray, float, np.ndarray]]:
        cv2 = self._cv2
        height, width = picture.shape[:2]
        scale = SIZE / max(height, width)
        small = cv2.resize(picture, (max(1, round(width * scale)), max(1, round(height * scale))))
        canvas = np.zeros((SIZE, SIZE, 3), np.uint8)
        canvas[: small.shape[0], : small.shape[1]] = small
        blob = cv2.dnn.blobFromImage(canvas, 1 / 128, (SIZE, SIZE), (127.5, 127.5, 127.5), swapRB=True)
        self._detector.setInput(blob)
        outputs = self._detector.forward(self._outputs)
        boxes, scores, points = [], [], []
        for stride in STRIDES:
            cells = (SIZE // stride) ** 2 * ANCHORS
            score = _output(outputs, cells, 1)[:, 0]
            distance = _output(outputs, cells, 4) * stride
            marks = _output(outputs, cells, 10) * stride
            grid = SIZE // stride
            ys, xs = np.mgrid[:grid, :grid]
            centres = np.repeat(np.stack([xs, ys], axis=-1).reshape(-1, 2) * stride, ANCHORS, axis=0).astype(np.float32)
            keep = score >= SCORE_MIN
            if not keep.any():
                continue
            c, d, m = centres[keep], distance[keep], marks[keep].reshape(-1, 5, 2)
            boxes.append(np.stack([c[:, 0] - d[:, 0], c[:, 1] - d[:, 1], c[:, 0] + d[:, 2], c[:, 1] + d[:, 3]], axis=1))
            points.append(m + c[:, None, :])
            scores.append(score[keep])
        if not boxes:
            return []
        all_boxes = np.concatenate(boxes) / scale
        all_scores = np.concatenate(scores)
        all_points = np.concatenate(points) / scale
        kept = _suppress(all_boxes, all_scores)
        out = []
        for index in kept:
            x1, y1, x2, y2 = all_boxes[index]
            if min(x2 - x1, y2 - y1) < FACE_MIN:
                continue
            out.append((all_boxes[index], float(all_scores[index]), all_points[index]))
        return out

    def _describe(self, picture: np.ndarray, box: np.ndarray, score: float, points: np.ndarray) -> Face:
        cv2 = self._cv2
        height, width = picture.shape[:2]
        aligned = align(picture, points)
        blob = cv2.dnn.blobFromImage(aligned, 1 / 127.5, (112, 112), (127.5, 127.5, 127.5), swapRB=True)
        self._recognizer.setInput(blob)
        vector = self._recognizer.forward().reshape(-1).astype(np.float32)
        vector /= float(np.linalg.norm(vector)) or 1.0
        x1, y1, x2, y2 = (float(v) for v in box)
        x1, y1 = max(0.0, x1), max(0.0, y1)
        x2, y2 = min(float(width), x2), min(float(height), y2)
        fraction = {"x": x1 / width, "y": y1 / height, "w": (x2 - x1) / width, "h": (y2 - y1) / height}
        return Face(fraction, score, points.tolist(), vector, quality(aligned, points, x2 - x1))


def _output(outputs: tuple, rows: int, columns: int) -> np.ndarray:
    """The detector's output of that shape; OpenCV does not keep their order."""
    for each in outputs:
        if each.shape[-2:] == (rows, columns) or each.shape == (rows, columns):
            return each.reshape(rows, columns)
    raise FacesOff("the face detector is not the expected model")


def _suppress(boxes: np.ndarray, scores: np.ndarray) -> list[int]:
    """Non-maximum suppression: the best of each set of overlapping boxes."""
    order = list(np.argsort(-scores))
    kept: list[int] = []
    areas = (boxes[:, 2] - boxes[:, 0]) * (boxes[:, 3] - boxes[:, 1])
    while order:
        best = order.pop(0)
        kept.append(int(best))
        rest = np.array(order, dtype=int)
        if not len(rest):
            break
        x1 = np.maximum(boxes[best, 0], boxes[rest, 0])
        y1 = np.maximum(boxes[best, 1], boxes[rest, 1])
        x2 = np.minimum(boxes[best, 2], boxes[rest, 2])
        y2 = np.minimum(boxes[best, 3], boxes[rest, 3])
        inter = np.clip(x2 - x1, 0, None) * np.clip(y2 - y1, 0, None)
        overlap = inter / (areas[best] + areas[rest] - inter)
        order = [int(each) for each, too_much in zip(rest, overlap > OVERLAP_MAX) if not too_much]
    return kept


def decode(data: bytes) -> np.ndarray:
    """An image file's bytes as BGR pixels, turned upright by its EXIF."""
    from PIL import Image as Pil
    from PIL import ImageOps

    picture = Pil.open(io.BytesIO(data))
    picture = ImageOps.exif_transpose(picture).convert("RGB")
    return np.asarray(picture)[:, :, ::-1].copy()


def align(picture: np.ndarray, points: np.ndarray) -> np.ndarray:
    """The face straightened and scaled to ArcFace's 112x112."""
    import cv2

    matrix, _ = cv2.estimateAffinePartial2D(np.asarray(points, dtype=np.float32), TEMPLATE, method=cv2.LMEDS)
    if matrix is None:
        matrix = np.array([[1, 0, 0], [0, 1, 0]], dtype=np.float32)
    return cv2.warpAffine(picture, matrix, (112, 112), borderValue=0)


def quality(aligned: np.ndarray, points: np.ndarray, size: float) -> float:
    """0..1 from the face's size, its sharpness and how squarely it faces the
    camera: what makes a good likeness to send an AI service."""
    import cv2

    gray = cv2.cvtColor(aligned, cv2.COLOR_BGR2GRAY)
    sharp = min(1.0, float(cv2.Laplacian(gray, cv2.CV_64F).var()) / 300.0)
    big = min(1.0, size / 160.0)
    left, right, nose = (np.asarray(p, dtype=np.float32) for p in points[:3])
    middle = (left + right) / 2
    eyes = float(np.linalg.norm(right - left)) or 1.0
    frontal = max(0.0, 1.0 - abs(float(nose[0] - middle[0])) / eyes * 2)
    return round(0.4 * frontal + 0.35 * sharp + 0.25 * big, 3)


def smile(points: list[list[float]]) -> float:
    """How wide the mouth is for the face's size: mouth corners apart over
    eyes apart. Around 0.8 at rest and over 0.95 in a broad smile; only
    meaningful against the same person's other faces."""
    left, right, _, mouth_left, mouth_right = (np.asarray(p, dtype=np.float32) for p in points[:5])
    eyes = float(np.linalg.norm(right - left)) or 1.0
    return round(float(np.linalg.norm(mouth_right - mouth_left)) / eyes, 3)


CROP = 128


def crop_jpeg(picture: np.ndarray, box: dict, size: int = CROP, margin: float = 0.25) -> bytes:
    """A square JPEG of the face with some room around it."""
    from PIL import Image as Pil

    height, width = picture.shape[:2]
    cx = (box["x"] + box["w"] / 2) * width
    cy = (box["y"] + box["h"] / 2) * height
    side = max(box["w"] * width, box["h"] * height) * (1 + 2 * margin)
    x1, y1 = int(max(0, cx - side / 2)), int(max(0, cy - side / 2))
    x2, y2 = int(min(width, cx + side / 2)), int(min(height, cy + side / 2))
    face = Pil.fromarray(picture[y1:y2, x1:x2, ::-1].copy()).resize((size, size))
    out = io.BytesIO()
    face.save(out, "JPEG", quality=85)
    return out.getvalue()


def similarity(a: np.ndarray, b: np.ndarray) -> float:
    return float(np.dot(a, b))


def to_bytes(vector: np.ndarray) -> bytes:
    return np.asarray(vector, dtype=np.float32).tobytes()


def from_bytes(data: bytes) -> np.ndarray:
    return np.frombuffer(data, dtype=np.float32)
