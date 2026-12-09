"""pbrec.py: minimal recorder for the PlayBridge capture payload (PS5 13.60, TCP 9076). No PSN, no updates, no extra packages.
Usage: python pbrec.py OUT_BASENAME [--host IP] [--res 1440|1080|2160] [--codec h264|hevc] [--mbps N] [--seconds S]
Stops after --seconds, on Ctrl+C, or when the file OUT_BASENAME.stop appears. Writes OUT.<h264|hevc>, OUT.aac, OUT.vpts, OUT.apts
(90 kHz timestamps, one per packet), then muxes OUT.mkv with ffmpeg using the console's own timestamps."""
import argparse, json, os, queue, socket, struct, subprocess, sys, threading, time

def _ffmpeg():
    if os.environ.get('PS5REC_FFMPEG'): return os.environ['PS5REC_FFMPEG']
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        import shutil
        return shutil.which('ffmpeg') or 'ffmpeg'
FF = _ffmpeg()
PB_ELF = os.environ.get('PS5REC_PB_ELF') or os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'payload', 'bin', 'PlayBridge_local.elf')
HDR = struct.Struct('<4sBBHIQQI')
RES = {'1080': 4, '1440': 5, '2160': 6}
OK_RATES = {('h264', 4): (8, 12, 16, 20, 30), ('h264', 5): (20, 30, 50), ('h264', 6): (40, 60, 80),
            ('hevc', 4): (8, 12, 16), ('hevc', 5): (15, 20, 30), ('hevc', 6): (20, 30, 40)}

def exact(s, n):
    b = bytearray()
    while len(b) < n:
        c = s.recv(n - len(b))
        if not c: raise ConnectionError('stream closed')
        b += c
    return bytes(b)

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('out'); ap.add_argument('--host', default='', help='the PS5 address')
    ap.add_argument('--res', default='1440'); ap.add_argument('--codec', default='h264'); ap.add_argument('--mbps', type=int, default=50)
    ap.add_argument('--seconds', type=float, default=0)
    ap.add_argument('--container', default='mkv', choices=('mkv', 'mp4'))
    ap.add_argument('--from-psav', help='a recording made on the console (PlayBridge local mode): convert it instead of receiving')
    a = ap.parse_args()
    if a.from_psav: return from_psav(a.from_psav, a.out, a.container)
    res = RES[a.res]; codec = 1 if a.codec == 'hevc' else 0
    if a.mbps not in OK_RATES[(a.codec, res)]: sys.exit(f'bitrate must be one of {OK_RATES[(a.codec, res)]} Mbit/s for {a.codec} {a.res}p')
    ext = 'hevc' if codec else 'h264'
    try: s = socket.create_connection((a.host, 9076), timeout=3)
    except OSError:   # payload not running: send our own build to the ELF loader, then connect
        elf = open(PB_ELF, 'rb').read()
        with socket.create_connection((a.host, 9021), timeout=10) as l: l.sendall(elf)
        print('payload sent'); time.sleep(3); s = socket.create_connection((a.host, 9076), timeout=10)
    s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    s.sendall(struct.pack('<4sIII', b'PBO1', 60, a.mbps * 1_000_000, res | codec << 8))
    fv, fa = open(a.out + '.' + ext, 'wb'), open(a.out + '.aac', 'wb')
    vp, apl = open(a.out + '.vpts', 'w'), open(a.out + '.apts', 'w')
    start = time.time(); nv = na = nbytes = 0; last_print = start; stopfile = a.out + '.stop'
    last_pkt = start
    # 2026-12-08: disk writes go through a RAM queue to a writer thread. Before, a busy K: (HDD; a 22 GB mux running at the same
    # time) blocked f.write for up to 26 s, the socket was not read meanwhile, and the console closed the stream.
    MAXQ = 1500 << 20; wq = queue.Queue(); qb = [0, 0]; werr = []; ql = threading.Lock()   # qb = [bytes queued, peak]
    def writer():
        while True:
            it = wq.get()
            if it is None: return
            f, d = it
            if werr: continue
            t = time.time()
            try: f.write(d)
            except Exception as e: werr.append(e); continue
            dt = time.time() - t
            if dt >= 2.0: print(f'disk slow {dt:.1f} s at {time.time() - start:.0f} s', flush=True)
            with ql: qb[0] -= len(d)
    def put(f, d):
        with ql: qb[0] += len(d); qb[1] = max(qb[1], qb[0])
        wq.put((f, d))
    wt = threading.Thread(target=writer, daemon=True); wt.start()
    try:
        while True:
            if werr: raise werr[0]
            while qb[0] > MAXQ and not werr: time.sleep(0.05)   # RAM buffer full: only now does the disk hold the stream back
            magic, ver, kind, _, size, pts, dts, _ = HDR.unpack(exact(s, 32))
            t_pkt = time.time()   # stalls here are the console/network only (disk writes no longer block this loop)
            if nv + na and t_pkt - last_pkt >= 1.0: print(f'stall {t_pkt - last_pkt:.1f} s at {t_pkt - start:.0f} s', flush=True)
            last_pkt = t_pkt
            if magic != b'PSAV' or ver != 1 or kind not in (1, 2, 3) or not 0 < size <= 0x200200: raise ValueError('bad packet header')
            body = exact(s, size); nbytes += size
            if kind == 3: print('PS5:', body.decode('utf8', 'replace'), flush=True); continue
            if kind == 1: put(fv, body); put(vp, f'{pts}\n'); nv += 1
            else: put(fa, body); put(apl, f'{pts}\n'); na += 1
            now = time.time()
            if now - last_print >= 5:
                el = now - start; buf = f'  buf {qb[0] >> 20} MB (peak {qb[1] >> 20})' if qb[1] >= 64 << 20 else ''
                print(f'{el:6.0f} s  video {nv} ({nv/el:.1f}/s)  audio {na}  {nbytes*8/el/1e6:.1f} Mbit/s{buf}', flush=True); last_print = now
            if (a.seconds and now - start >= a.seconds) or os.path.exists(stopfile): break
    except KeyboardInterrupt: pass
    except Exception as e: print('stopped:', e)
    finally:
        s.close(); wq.put(None); wt.join()   # everything received is on disk before the files close
        fv.close(); fa.close(); vp.close(); apl.close()
        if werr: print('disk write failed:', werr[0], flush=True)   # not 'stopped:' (the loop already reported it)
        if qb[1] >= 64 << 20: print(f'peak RAM buffer {qb[1] >> 20} MB', flush=True)
        if os.path.exists(stopfile): os.remove(stopfile)
    print(f'received {nv} video / {na} audio packets in {time.time()-start:.0f} s')
    mux(a.out, ext, a.container)

def from_psav(psav, out, container='mp4'):
    """2026-12-08: a recording made ON the console (PlayBridge OPTION_LOCAL writes the same PSAV records it would send) -> the same
    raw files as a live recording, then the usual mux. A cut-off last record (console stopped mid-write) is skipped."""
    ext = 'h264'; nv = na = 0; fv = None
    with open(psav, 'rb') as f, open(out + '.aac', 'wb') as fa, open(out + '.vpts', 'w') as vp, open(out + '.apts', 'w') as apl:
        while True:
            h = f.read(32)
            if len(h) < 32: break
            magic, ver, kind, _, size, pts, dts, _ = HDR.unpack(h)
            if magic != b'PSAV' or ver != 1 or kind not in (1, 2, 3) or not 0 < size <= 0x200200: print('bad record at byte', f.tell() - 32, flush=True); break
            body = f.read(size)
            if len(body) < size: print('last record cut off, skipped', flush=True); break
            if kind == 3:
                t = body.decode('utf8', 'replace'); print('PS5:', t, flush=True)
                try:
                    if json.loads(t).get('codec') == 1 and fv is None: ext = 'hevc'
                except ValueError: pass
                continue
            if kind == 1:
                if fv is None: fv = open(out + '.' + ext, 'wb')
                fv.write(body); vp.write(f'{pts}\n'); nv += 1
            else: fa.write(body); apl.write(f'{pts}\n'); na += 1
    if fv: fv.close()
    print(f'received {nv} video / {na} audio packets from {os.path.basename(psav)}', flush=True)
    if nv: mux(out, ext, container)

def mux(out, ext, container='mkv'):
    """Timestamps: the console's video pts (90 kHz) -> an mkvtimestamp_v2-style concat via ffmpeg's -itsoffset is not enough when
    frames are dropped, so build the video track with setts from the pts list's start and the constant 60 fps step, then check drift."""
    v = [int(x) for x in open(out + '.vpts')]; au = [int(x) for x in open(out + '.apts')]
    if not v: return
    t0 = min(v[0], au[0] if au else v[0])
    gaps = sum(1 for i in range(1, len(v)) if v[i] - v[i-1] > 1.5 * 1500)
    span = (v[-1] - v[0]) / 90000; print(f'video span {span:.2f} s, {len(v)} frames, {gaps} gaps longer than 1.5 frames')
    voff = (v[0] - t0) / 90000; aoff = ((au[0] - t0) / 90000) if au else 0
    # The console sends 59.94 fps (pts step 1501.5 at 90 kHz), not 60: muxing at a flat 60 made the picture run 0.1% fast
    # and the sound fell 1.2 s behind after 20 minutes (found 2026-12-06). Take the rate from the console's own pts.
    steps = [v[i] - v[i-1] for i in range(1, len(v)) if 0 < v[i] - v[i-1] <= 1.5 * 1500]
    avg = sum(steps) / len(steps) if steps else 1500.0
    rate = '60000/1001' if abs(avg - 1501.5) < 0.6 else ('60' if abs(avg - 1500) < 0.6 else f'{90000 / avg:.5f}')
    adur = (au[-1] - au[0]) / 90000 if au else 0
    print(f'video pts step {avg:.2f} -> rate {rate}; audio span {adur:.2f} s vs video span {span:.2f} s')
    cmd = [FF, '-hide_banner', '-loglevel', 'error', '-y', '-r', rate, '-itsoffset', f'{voff:.4f}', '-f', ext, '-i', out + '.' + ext]
    if au: cmd += ['-itsoffset', f'{aoff:.4f}', '-f', 'aac', '-i', out + '.aac', '-map', '0:v', '-map', '1:a']
    cmd += ['-c', 'copy']
    if container == 'mp4':   # plays in a phone browser and saves to iPhone Photos (timescale 60000 + creation_time)
        cmd += ['-tag:v', 'avc1' if ext == 'h264' else 'hvc1', '-video_track_timescale', '60000', '-metadata', 'creation_time=now', '-movflags', '+faststart']
    cmd += [out + '.' + container]
    subprocess.run(cmd, check=True); print('saved', out + '.' + container)

if __name__ == '__main__':
    main()
