@echo off
rem Builds dist\BVRE-PS5\BVRE-PS5.exe (the Windows app of the release). Run from the repository root.
pip install pyinstaller imageio-ffmpeg
pyinstaller --noconfirm --onedir --console --name BVRE-PS5 --paths recorder --hidden-import pbrec ^
  --add-data "recorder/index.html;." --add-data "recorder/pbrec.py;." ^
  --add-data "payload/bin/PlayBridge_local.elf;payload/bin" --add-data "payload/bin/ps5-recorder.elf;payload/bin" ^
  --collect-all imageio_ffmpeg recorder/server.py
