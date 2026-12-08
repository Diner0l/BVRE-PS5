# Changes to PlayBridge

`payload/src` is [PlayBridge](https://github.com/ramalhoboss/PlayBridge) v1.9.0 (GPL-3.0) by ramalhoboss, with these
changes (2026-12):

`payload/capture-options.h`
* The rate control can be overridden from `/data/playbridge-rc.txt` with these keys:
  * `rate`, `budget`, `initial`, `minqp`;
  * `maxqp`, new;
  * `framebudget`, new: the encoder's per-frame byte limit, which was fixed at 1 MiB.
* In local mode, `/data/playbridge-rc-local.txt` is read first.
* New option flag `OPTION_LOCAL` (4).

`payload/stream-av3.c`
* **Local mode** (`OPTION_LOCAL`). The PC only sends the 16-byte request and disconnects.
  * Every PSAV record goes into a RAM ring buffer of 96 MB (smaller if memory is short).
  * A writer thread stores the records in `/data/pbrec/NAME.psav`.
  * `NAME` comes from `/data/pbrec/next.txt`.
  * The file `/data/pbrec/stop` ends the recording.
  * `/data/pbrec/status.txt` is rewritten every 2 s.
  * No notifications are shown while recording, because the capture would include them.
* **AUTOREC build** (`-DAUTOREC`). It starts a local recording without any PC, after a 6 s notice. Run again while a
  recording is running, it stops that recording instead.
* Notice texts are macros: English by default, Russian with `-DNOTICE_RU`.

Everything else is unchanged.
