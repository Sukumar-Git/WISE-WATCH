# Vendored libraries

- ffmpeg/: @ffmpeg/ffmpeg 0.12.15 (MIT), ESM build. Kept local so its worker loads from the same origin.
- ffmpeg-util/: @ffmpeg/util 0.12.2 (MIT).

The ffmpeg core (@ffmpeg/core 0.12.10) and ONNX Runtime Web 1.20.1 load from the jsDelivr CDN on first use.
