# Sonora FFmpeg/LAME runtime and corresponding source

Sonora bundles a small, shared-library FFmpeg 8.1.3 build and LAME 4.1 for local audio import, sample editing, validation, and MP3 export. FFmpeg and LAME are separately replaceable shared components; the Sonora Python application is not linked to them.

## Contents

- `binaries/`: exact FFmpeg CLI and shared-library runtime used by the Windows x64 application.
- `source/ffmpeg-8.1.3.tar.xz`: unmodified upstream FFmpeg 8.1.3 source archive.
- `source/lame-4.1.tar.gz`: unmodified upstream LAME 4.1 source archive.
- `patches/`: minimal FFmpeg changes used to support Windows GNU Make/MinGW response files.
- `licenses/`: license texts, LAME's use notice, and FFmpeg upstream license overview.
- `binaries-SHA256SUMS.txt`: SHA-256 hashes for every shipped runtime binary.
- `build-windows.md`: build configuration and reproducibility steps.

FFmpeg was built with GPL, version-3, nonfree and autodetection disabled; it uses LGPL-compatible features and links to the separately replaceable LAME shared DLL. The LGPL requires that recipients be able to replace the libraries; the installed FFmpeg CLI and DLLs are placed together in the replaceable `ffmpeg/` directory beside the application executable for this reason. FFmpeg's configuration does not enable external network support, hardware backends, or any GPL codec library.

LAME 4.1's source identifies its license as the GNU Library General Public License version 2 and says commercial programs may use it when its LGPL restrictions are followed; the LAME notice also requests acknowledgement and a link to https://lame.sourceforge.io/. Any patent considerations remain subject to the rights and requirements applicable in the recipient's jurisdiction. This package is not legal advice. Review the included license texts and the notices in the application before redistribution.
