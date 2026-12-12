# PLAYMIX

Play the same audio on several Bluetooth earphones, in sync.

## Features
- Play one video or audio file on 2+ Bluetooth earphones at once
- Playlist queue, repeat, shuffle
- Per-earphone sync delay (ms) and video delay
- Automatic video quality (360p to 1080p) based on the PC
- Fit / Fill / Stretch picture modes
- Keyboard shortcuts, fullscreen, auto-hiding controls

## Requirements
- Windows 10 or 11
- Python 3.10+ (only if running from source)
- FFmpeg (`ffmpeg.exe` and `ffprobe.exe`)

## Run from source

    pip install -r requirements.txt
    python app.py

Put `ffmpeg.exe` and `ffprobe.exe` in the same folder as `app.py`.

## Build the .exe

    pip install pyinstaller
    python -m PyInstaller --onefile --windowed --name PLAYMIX --icon=playmix.ico --collect-all sounddevice app.py

Then copy `ffmpeg.exe`, `ffprobe.exe`, `playmix.png` and `playmix.ico` next to `dist\PLAYMIX.exe`.

## Tested earphones
| Earphone | Mode | Result |
|---|---|---|
| Mivi DuoPods C1 | Headphones | Works |
| realme Buds Wireless 3 Neo | Headphones | Works |
| AIRBASS-Y1 Pro | Headphones | Works |

## Known limitations
- Earphones must be in Headphones (music) mode, not Headset (call) mode.
- Long movies may drift slightly between earphones.
- Picture is decoded by FFmpeg and drawn by Python, so it is less smooth than VLC on weak PCs.

## License
MIT. See LICENSE.
