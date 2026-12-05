"""Executable preflight for advanced conversion and TableFormer dependencies."""
from importlib.metadata import distributions, version
import json
import re

import cv2
import numpy as np
from docling_core.types.doc import BoundingBox, CoordOrigin
from docling.datamodel.spatial import BoundingBoxSpatialIndex
from docling_ibm_models.tableformer.data_management.tf_predictor import TFPredictor
from scipy.optimize import linear_sum_assignment


def main() -> None:
    packages = {re.sub(r"[-_.]+", "-", d.metadata["Name"]).lower()
                for d in distributions()}
    providers = packages & {"opencv-python", "opencv-python-headless",
                            "opencv-contrib-python", "opencv-contrib-python-headless"}
    if providers != {"opencv-python-headless"}:
        raise RuntimeError(f"unexpected OpenCV providers: {sorted(providers)}")
    if version("docling-ibm-models") != "4.0.5" or version("opencv-python-headless") != "4.13.0.92":
        raise RuntimeError("TableFormer dependency profile changed")
    if not callable(TFPredictor):
        raise RuntimeError("TableFormer predictor unavailable")
    pixels = np.zeros((8, 8, 3), dtype=np.uint8)
    resized = cv2.resize(pixels, (4, 4), interpolation=cv2.INTER_LINEAR)
    if resized.shape != (4, 4, 3) or resized.dtype != np.uint8 or np.any(resized):
        raise RuntimeError("OpenCV native resize contract failed")

    # Reproduce the actual failed Docling spatial-index construction path.
    index = BoundingBoxSpatialIndex()
    first = BoundingBox(l=10, t=10, r=30, b=30, coord_origin=CoordOrigin.TOPLEFT)
    second = BoundingBox(l=60, t=60, r=80, b=80, coord_origin=CoordOrigin.TOPLEFT)
    query = BoundingBox(l=20, t=20, r=40, b=40, coord_origin=CoordOrigin.TOPLEFT)
    index.insert(17, first)
    index.insert(29, second)
    if set(index.intersection(query)) != {17}:
        raise RuntimeError("Docling spatial-index intersection contract failed")
    index.delete(17, first)
    if list(index.intersection(query)) or set(index.intersection(second)) != {29}:
        raise RuntimeError("Docling spatial-index deletion contract failed")

    # Exercise SciPy's compiled assignment implementation against the NumPy ABI.
    rows, columns = linear_sum_assignment(np.array([[9, 1], [2, 8]], dtype=np.float64))
    if rows.tolist() != [0, 1] or columns.tolist() != [1, 0]:
        raise RuntimeError("SciPy assignment contract failed")
    print(json.dumps({
        "scope": "advanced_conversion_dependency_preflight",
        "status": "passed",
        "tableformer_import": True,
        "opencv_native_resize": True,
        "docling_spatial_index": True,
        "scipy_assignment": True,
        "versions": {name: version(name) for name in (
            "docling-slim", "docling-ibm-models", "opencv-python-headless",
            "numpy", "rtree", "scipy",
        )},
    }, sort_keys=True))


if __name__ == "__main__":
    main()
