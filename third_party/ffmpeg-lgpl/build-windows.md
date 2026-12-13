# Rebuilding the bundled FFmpeg runtime (Windows x64)

This recipe records the FFmpeg 8.1.3 shared build used by Sonora. It expects MSYS2 with GNU Make, `patch`, `tar`, and `nasm`, plus LLVM-MinGW x86_64 UCRT (clang, ar, dlltool, nm, ranlib, strip). It was exercised with llvm-mingw 20261202 (LLVM 23.1.7). Source archives are in `source/`; check them against the hashes below before building.

## Source hashes

- FFmpeg 8.1.3: `7138d28c96d9d3e3af4ee3d8cad72741f8ffb40da90c1112235dea3ecd3178a3` (`ffmpeg-8.1.3.tar.xz`)
- LAME 4.1: `9e429838b6f7d222c1c8b13aba22adf51a3dbb5e85ef835a1a9dc3d17967bb11` (`lame-4.1.tar.gz`)
- llvm-mingw 20261202 UCRT x86_64 ZIP: `89853ceeae5863c9e69b13576d0da910b586aff5b250a3a4c2951cd71b497158` (toolchain archive; download separately from the project's GitHub releases).

## Build outline

Use short paths without spaces for `WORK`, `TOOLCHAIN`, and `PREFIX` (or correctly translate paths when crossing MSYS/Windows). Add the toolchain's `bin` directory to `PATH`; set `CC`, `AR`, `NM`, `RANLIB`, and `STRIP` to their `x86_64-w64-mingw32-*` LLVM-MinGW tools. The `patches/` changes are against pristine FFmpeg 8.1.3 and address response-file handling in GNU Make and the Windows export-definition helper; apply all three before configuring.

Build LAME as a shared library first:

```sh
mkdir -p "$WORK" "$PREFIX/lame"
tar -xzf source/lame-4.1.tar.gz -C "$WORK"
cd "$WORK/lame-4.1"
./configure --build=x86_64-pc-msys --host=x86_64-w64-mingw32 \
  --prefix="$PREFIX/lame" --enable-shared --disable-static \
  --disable-frontend --disable-analyzer-hooks --disable-decoder \
  CFLAGS=-O2 CC=x86_64-w64-mingw32-clang
make -j2
make install
```

The exercised LAME build used the x86_64-w64-mingw32-clang UCRT compiler, produced `libmp3lame-0.dll`, and kept the library shared (no static archive is linked into FFmpeg).

Extract FFmpeg, apply `patches/library.mak.patch`, `patches/configure.patch`, and `patches/makedef.patch`, then configure and build:

```sh
tar -xJf source/ffmpeg-8.1.3.tar.xz -C "$WORK"
cd "$WORK/ffmpeg-8.1.3"
patch -p1 < /path/to/third_party/ffmpeg-lgpl/patches/library.mak.patch
patch -p1 < /path/to/third_party/ffmpeg-lgpl/patches/configure.patch
patch -p1 < /path/to/third_party/ffmpeg-lgpl/patches/makedef.patch
./configure --prefix="$PREFIX/ffmpeg" \
  --target-os=mingw32 --arch=x86_64 --enable-cross-compile \
  --cross-prefix=x86_64-w64-mingw32- \
  --cc=x86_64-w64-mingw32-clang \
  --ar=x86_64-w64-mingw32-ar \
  --nm=x86_64-w64-mingw32-nm \
  --ranlib=x86_64-w64-mingw32-ranlib \
  --strip=x86_64-w64-mingw32-strip \
  --disable-static --enable-shared --enable-ffmpeg \
  --disable-ffplay --disable-ffprobe --disable-avdevice \
  --disable-swscale --enable-avfilter --enable-libmp3lame \
  --disable-autodetect --disable-network --disable-doc --disable-debug \
  --disable-x86asm \
  --extra-cflags="-I$PREFIX/lame/include" \
  --extra-ldflags="-L$PREFIX/lame/lib"
make -j2
make install
```

The exact exercised FFmpeg configuration is recorded in the `FFMPEG_CONFIGURATION` line in FFmpeg's generated `ffbuild/config.mak`. Verify `CONFIG_GPL 0`, `CONFIG_GPLV3 0`, `CONFIG_VERSION3 0`, `CONFIG_NONFREE 0`, `CONFIG_SHARED yes`, `CONFIG_STATIC 0`, `CONFIG_AVFILTER yes`, and `CONFIG_LIBMP3LAME yes` in the generated configuration. Inspect dependencies with LLVM `objdump -p`; only the shipped FFmpeg/LAME DLLs and Windows system DLLs should be required.

Copy `ffmpeg.exe`, `avcodec-62.dll`, `avfilter-11.dll`, `avformat-62.dll`, `avutil-60.dll`, `swresample-6.dll`, and `libmp3lame-0.dll` from the install `bin` directories into `binaries/`. Generate `binaries-SHA256SUMS.txt` again after reproducing the build. Check FFmpeg `-version`, format/codec/filter listings, and the application-level import, editing, validation, and MP3 export tests before distributing a rebuilt set.

This documents the build configuration and tested source/toolchain inputs. A byte-identical rebuild is not promised because build paths, timestamps, and toolchain details can affect outputs.
