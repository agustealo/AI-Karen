"""Executable preflight for TableFormer optional native dependency closure."""
from importlib.metadata import distributions, version
import re

import cv2
import numpy as np
from docling_ibm_models.tableformer.data_management.tf_predictor import TFPredictor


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
    # Exercise the native extension against the resolved NumPy ABI.
    pixels = np.zeros((8, 8, 3), dtype=np.uint8)
    resized = cv2.resize(pixels, (4, 4), interpolation=cv2.INTER_LINEAR)
    if resized.shape != (4, 4, 3) or resized.dtype != np.uint8 or np.any(resized):
        raise RuntimeError("OpenCV native resize contract failed")
    print(f"TableFormer dependency preflight passed: cv2={cv2.__version__}, numpy={np.__version__}")


if __name__ == "__main__":
    main()
