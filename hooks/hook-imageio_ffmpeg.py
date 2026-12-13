"""Do not collect imageio-ffmpeg's unrelated upstream FFmpeg executable."""

# Sonora supplies its own LGPL shared-library FFmpeg build at the same
# importlib.resources location. The package itself remains importable, but the
# hook must not bundle imageio-ffmpeg's default GPL-enabled binary.
datas = []
hiddenimports = ["imageio_ffmpeg.binaries"]
