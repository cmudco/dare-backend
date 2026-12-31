#!/usr/bin/env bash
# Native Debian/Ubuntu hosts need the same OpenCV libraries as our Docker image.
set -euo pipefail
sudo apt-get update
sudo apt-get install -y --no-install-recommends libglib2.0-0
# Replaced by opencv-python-headless and pypdf. Both OpenCV builds own the cv2 files, so the
# old one has to go before the new one is installed.
pip uninstall -y opencv-python PyPDF2
