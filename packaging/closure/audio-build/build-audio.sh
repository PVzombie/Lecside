#!/bin/sh
# Run from an unmodified FFmpeg 7.1.1 source directory on Windows x64.
# Toolchain: w64devkit 2.11.0, x86_64-w64-mingw32-gcc.
set -eu
sh ./configure \
    --target-os=mingw32 --arch=x86_64 --cc=gcc \
    --disable-static --enable-shared --disable-autodetect --disable-network \
    --disable-gpl --disable-nonfree --disable-version3 --disable-programs \
    --disable-doc --disable-debug --disable-x86asm --disable-everything \
    --enable-protocol=file,pipe \
    --enable-demuxer=wav,mp3,mov,flac,ogg,aac,aiff,asf,matroska,avi,amr,ac3,eac3,caf,w64,au,mpegts,mpegps \
    '--enable-decoder=pcm_*,adpcm_*,mp1*,mp2*,mp3*,aac,aac_latm,alac,flac,vorbis,opus,wmav1,wmav2,wmapro,wmalossless,amrnb,amrwb,ac3,eac3,speex' \
    --enable-parser=aac,aac_latm,ac3,flac,mpegaudio,opus,vorbis \
    --enable-encoder=pcm_s16le --enable-muxer=wav \
    --enable-filter=abuffer,abuffersink,aresample,aformat,anull
# The unversioned link in a Windows build tree can be a regular file.
make -j8 'LN_S=cp -f'
