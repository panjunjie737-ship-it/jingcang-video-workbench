# Local product cutout model

This folder contains IS-Net general-use ONNX weights used only to predict alpha.
No source RGB values are synthesized or repainted. Inference stays on the local
CPU; runtime has no downloader and does not send product images to a service.

## Provenance
- Research/model project: https://github.com/xuebinqin/DIS (Apache-2.0).
- Published ONNX conversion: https://github.com/danielgatis/rembg/releases/download/v0.0.0/isnet-general-use.onnx
- Reference preprocessing/postprocessing: https://github.com/danielgatis/rembg/blob/main/rembg/sessions/dis_general_use.py and base.py (MIT).
- Official rembg MD5: fc16ebd8b0c10d971d3513d564d01e29 (verified).
- Pinned SHA-256: 60920e99c45464f2ba57bee2ad08c919a52bbf852739e96947fbb4358c0d964a
- File size: 178648008 bytes.

Install Python dependencies from ../../requirements-cutout.txt. Model file must
be provisioned here as isnet-general-use.onnx. A missing dependency/model or bad
hash returns needs_review and retains the original; it never falls back to the
old threshold algorithm that could damage a white spray head.

## Rendering policy
The 1024px IS-Net alpha prediction is resized to the original canvas, thresholded
at 96/255, cleaned with Pillow MedianFilter(3), feathered at 0.65 px, and cropped
to its nonzero alpha bounds. Only alpha changes; original RGB values remain exact.
Already-transparent images bypass inference and keep their original RGBA pixels.
The derived asset stores source hash, model hash, algorithm version, crop and its
own content hash. Existing saved layouts adopt derived images only after save.

## Dependency origins/licenses
Pillow 12.3.0: https://pypi.org/project/pillow/12.3.0/ (MIT-CMU)
NumPy 2.3.5: https://pypi.org/project/numpy/2.3.5/ (BSD-3-Clause)
ONNX Runtime 1.31.0: https://pypi.org/project/onnxruntime/1.31.0/ (MIT)
Python wheels retain their distribution license files.
## Verified Windows runtime wheel
ONNX Runtime CPython 3.12 Windows amd64 wheel:
`onnxruntime-1.31.0-cp312-cp312-win_amd64.whl`.
SHA-256: `09d56445c1753e66e0912de69d3f0184016ad9a191dcd6925bf5dd570d2bfbe5`.
Verified against https://pypi.org/pypi/onnxruntime/1.31.0/json.

## Runtime bounds
The cached CPU session uses two intra-op threads and one inter-op thread.
Inference is serialized; the memory arena and persistent memory pattern are disabled.
On the current machine, two 1200x1200 product images took 3.16 s (cold) and 2.15 s
(warm), with a peak working set of about 748 MB and 258 MB after inference.
These are observed measurements, not a guarantee for every machine or image.
