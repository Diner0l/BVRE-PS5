# BVRE-PS5

**Best Video Recorder Ever for PS5**: the console records gameplay straight into its own storage at a far higher
bitrate than the built-in capture. No capture card, no PC needed while recording.

Record PS5 gameplay at a **much higher bitrate than the console's built-in capture**: up to 1440p (depending on your screen, see
below), 60 fps, H.264 at roughly 30–100 Mbit/s, with no re-encoding. You control it from a small web page on your PC or phone. You can also
start and stop it from the PS5 itself.

The interface is available in English, 中文, 日本語, Русский, Español and Italiano. Switch with the 🌐 button at
the top right; the choice is remembered.

## Download

**[⬇ Latest release](https://github.com/Diner0l/BVRE-PS5/releases/latest)**

| Your PC | Download | Start |
|---|---|---|
| **Windows** | `BVRE-PS5-v1.2.0-windows.zip` | Unpack it and double-click **`BVRE-PS5.exe`**. You don't need Python or anything else. |
| **macOS / Linux** | `BVRE-PS5-v1.2.0-mac-linux.zip` | Unpack it. Run `pip3 install -r requirements.txt` once, then `./start.sh`. Needs Python 3.9+. |

After that:
1. The page opens in your browser.
2. The app finds your PS5 and starts the capture payload on it by itself. You don't need to copy anything to the console.
3. Press **Record**.

What the PS5 needs is listed under [Requirements](#requirements).

> **Windows says "Windows protected your PC"?** Click **More info**, then **Run anyway**. The app is not code-signed.
> If the firewall asks, allow **Private networks**. The app needs this to reach the PS5 and to let your phone open the page.

## Built-in capture vs BVRE-PS5

The same spot, recorded twice on the same PS5: once with the console's own capture, once with BVRE-PS5 on the
console. The built-in capture gave **1080p, VP9, 15.9 Mbit/s**; BVRE-PS5 gave **1440p, H.264, 52.6 Mbit/s**.

![PS5 built-in capture vs BVRE-PS5: full frames and 2x zoomed crops](docs/compare.jpg)

Side-by-side video, with a 5× zoom where the distant bridge breaks off (left: built-in, right: BVRE-PS5):

https://github.com/user-attachments/assets/619e8b6a-3bb6-4a4d-90d9-56d9cc42a080

<p align="center"><img src="docs/ui.png" width="720" alt="The BVRE-PS5 page in English and Japanese, recording on the PS5"></p>

## Two ways to record

| | To the PC | On the PS5 |
|---|---|---|
| Where the video goes | over your network to the PC, saved as MP4 | to the console's own disk, then fetched to the PC |
| Network needed while recording | yes, a steady one (wired is best) | no |
| Bitrate | up to ~70 Mbit/s | up to ~100 Mbit/s (about 65 Mbit/s average while driving in a busy scene) |
| Good for | quick clips, watching the result right away | long sessions, Wi-Fi setups, maximum quality |

Recording to the PC continues automatically in a new file (`NAME_part2.mp4`, …) if the stream drops. A drop log
shows what happened and whether the network, the PC's disk or the console was at fault.

## Requirements

**PS5**
* Firmware **13.60**: the capture payload (PlayBridge) supports only this firmware.
* A jailbreak setup that provides:
  * an **FTP server on port 2121**;
  * **Payload Manager by PLK on port 8084**, which the recorder uses to start its payload.
* Video output **1440p** (or 1080p), **HDR off**, **120 Hz off**.
* **The recording resolution depends on your screen.** The capture follows the console's video output, and the PS5
  offers only the resolutions your TV or monitor accepts:
  * a 1080p TV or monitor gives 1080p recordings;
  * a 1440p monitor gives 1440p recordings;
  * a 4K TV (PS5 output 2160p) gives 1440p with the default quality setting. With the **experimental 4K** setting it
    records in 4K.
* 4K is **untested**: we have no 4K screen. If you try it, please tell us in an issue whether it works and what bitrate
  you get.

**PC** (Windows, macOS or Linux)
* **Windows:** nothing. The app from the release has Python and ffmpeg inside.
* **macOS / Linux, or running from source:** Python 3.9 or newer. Run `pip install -r requirements.txt` to install
  `imageio-ffmpeg`, which bundles ffmpeg. An `ffmpeg` already on PATH also works.
* The PC and the PS5 in the same home network.

## Start

**Windows:** double-click `BVRE-PS5.exe` from the release zip (see [Download](#download)).

**From source** (any OS):
```
pip install -r requirements.txt
python recorder/server.py
```

On Windows you can also double-click `start_windows.bat` in the source folder. The page opens at `http://localhost:8790`. The page also shows
the link for your phone (same Wi-Fi). If you use [Tailscale](https://tailscale.com), it shows one more link that works
from anywhere.

The recorder finds the PS5 in your network by itself. If it cannot, type the console's address into **Connection** on
the page. You can find it on the PS5 under Settings → Network → Connection Status → View Connection Status → IPv4
Address.

Recordings are saved to `Videos/BVRE-PS5` in your home folder. You can change the folder on the page.

## Recording from the PS5 itself (no phone, no PC)

On the page, under **Recordings on the PS5**, press **Add “Record on PS5” to the PS5 Payload Manager**.

After that, in the Payload Manager on the PS5:
1. Run **BVRE-PS5: record on PS5 (start/stop)**. A notice says the recording starts in 6 seconds.
2. Go back to the game. The 6-second wait keeps the notice out of the video.
3. To stop, run the same entry again.

Later, fetch the file with **⬇ fetch to PC** on the page. It is converted to MP4 automatically.

## Notes

* **Fetching big files:** close the game first. On some consoles a large transfer during play can freeze the PS5.
* **PS5 notifications are recorded too.** The capture includes the system overlay, so in-game notices show up in the
  video.
* **4K:** the console only captures at its output resolution. A 1440p monitor means 1440p recordings.

## Quality settings

The payload reads two small files on the console. The recorder creates them with the defaults below if they are
missing, and never overwrites your edits.

`/data/playbridge-rc.txt` controls recording to the PC:
```
rate=70000000
budget=140000000
initial=8000000
minqp=16
```

`/data/playbridge-rc-local.txt` controls recording on the PS5:
```
rate=100000000
budget=200000000
initial=8000000
minqp=6
maxqp=16
framebudget=2031616
```

* `rate` is the target bitrate in bits per second.
* `minqp` and `maxqp` limit the encoder's quantizer: lower means better quality and more bits. A lower `maxqp` forces
  more detail in busy scenes such as foliage, particles or rain.
* `/data/playbridge-rc-4k.txt` controls 4K (experimental) in both modes:
  `rate=80000000 budget=160000000 initial=8000000 minqp=14 framebudget=2031616`. A 4K frame is about 2.25 times bigger,
  so the minimum quantizer is higher to keep keyframes under the 2 MiB limit.
* `framebudget` is the largest single frame in bytes. Keyframes at high quality can exceed 1 MiB, and the encoder then
  drops the next frame. The PS5 refuses 2 MiB, so stay just below that.

## How it works

* **Payload** (`payload/`): a modified [PlayBridge](https://github.com/ramalhoboss/PlayBridge) 1.9.0, which uses the
  console's own hardware encoder through `libSceAvcap2`. Its changes are listed in [NOTICE.md](NOTICE.md). The main
  addition is a local mode: the same audio/video records that normally go to the PC are written to
  `/data/pbrec/NAME.psav` through a RAM ring buffer and a writer thread.
* **PC** (`recorder/`):
  * `server.py` is the web page and its API.
  * `pbrec.py` receives the stream, buffering disk writes in RAM so a busy disk never stalls the console. It then muxes
    the video into MP4 with ffmpeg (stream copy, using the console's timestamps).

## Building the payload

The prebuilt payloads are in `payload/bin`:
* `PlayBridge_local.elf` handles streaming and recording on the console;
* `ps5-recorder.elf` is the Payload Manager start/stop entry.

To build them yourself you need [ps5-payload-sdk](https://github.com/ps5-payload-dev/sdk) and clang/lld 18
(Linux or Docker):

```
cd payload/src
S=/path/to/ps5-payload-sdk
FLAGS="-target x86_64-sie-ps5 -std=c11 -O2 -fno-stack-protector -fno-plt -femulated-tls -Wall -Wextra -Werror -isystem $S/target/include"
LINK="-m elf_x86_64 -pie --eh-frame-hdr -z max-page-size=0x4000 -L $S/target/lib -T $S/ldscripts/elf_x86_64.x -lc $S/target/lib/crt1.o"
clang $FLAGS -c payload/stream-av3.c -o local.o && ld.lld $LINK local.o -lkernel_web -lSceLibcInternal -lSceNet --hash-style=gnu -o PlayBridge_local.elf
clang $FLAGS -DAUTOREC -c payload/stream-av3.c -o autorec.o && ld.lld $LINK autorec.o -lkernel_web -lSceLibcInternal -lSceNet --hash-style=gnu -o ps5-recorder.elf
```

## Troubleshooting

* **“PS5 not found”**
  * Check that the console is on and not in rest mode.
  * Check that the FTP server and the Payload Manager are running.
  * Check that both devices are on the same router. Guest Wi-Fi networks often isolate devices.
* **Drops while recording to the PC over Wi-Fi.** The console gives up when the PC does not take data for about a
  second. Use **On the PS5** mode or a cable.
* The **Drop log** link on the page shows every drop, stall and slow disk write, with a check of the console right
  after it.

## Other firmware: help wanted

BVRE-PS5 runs only on firmware **13.60** for now, for two reasons:
* The payload checks the firmware version at start and stops on any other version.
* It calls 7 unnamed functions in two system libraries by their offsets, and the offsets differ on every firmware:
  * 2 in `libSceAvcap2`: the capture status query and the codec header;
  * 5 in `libSceResourceArbitrator`: register, unregister, request, check state, channel.
  The places are marked in `payload/src/payload/stream-av3.c`.

To support another firmware, someone has to find those 7 functions in that firmware's libraries and test the build on
a real console. If you have a jailbroken PS5 on another firmware and want to help, **open an issue** with:
* your firmware version;
* whether you can test builds;
* the offsets, if you can find them yourself.

Please do not attach system files to issues.

## Credits

* [PlayBridge](https://github.com/ramalhoboss/PlayBridge) by ramalhoboss, GPL-3.0: the capture payload this project
  is built on.
* [ps5-payload-sdk](https://github.com/ps5-payload-dev/sdk).
* Payload Manager by PLK.
* [FFmpeg](https://ffmpeg.org) via [imageio-ffmpeg](https://github.com/imageio/imageio-ffmpeg).

## License

GPL-3.0, see [LICENSE](LICENSE). This is an independent homebrew project. It is not affiliated with or endorsed by
Sony Interactive Entertainment. Use it to record your own gameplay, at your own risk.
