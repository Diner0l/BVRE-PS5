"""BVRE-PS5 (Best Video Recorder Ever) - a small web app on the PC that records PS5 gameplay through a (modified) PlayBridge payload.

Two ways to record:
  * to the PC: the console streams the encoded video over the network and the PC saves it (auto-continues after a drop);
  * on the PS5: the console writes the same stream to its own disk (no network involved), and the PC fetches it later.

Run:  python server.py   ->  http://localhost:8790   (from a phone in the same network: http://<PC address>:8790)
License: GPL-3.0 (see LICENSE). Uses PlayBridge (https://github.com/ramalhoboss/PlayBridge, GPL-3.0)."""
import ftplib, hashlib, io, json, os, re, shutil, socket, struct, subprocess, sys, threading, time, urllib.parse, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

FROZEN = getattr(sys, 'frozen', False)   # BVRE-PS5.exe (PyInstaller): bundled files in sys._MEIPASS, settings next to the exe
if FROZEN:
    HERE = ROOT = sys._MEIPASS
    DATA = os.path.dirname(sys.executable)
    try:
        open(os.path.join(DATA, '.write_test'), 'w').close(); os.remove(os.path.join(DATA, '.write_test'))
    except OSError:                       # e.g. unpacked into Program Files: keep the settings in %APPDATA%
        DATA = os.path.join(os.environ.get('APPDATA') or os.path.expanduser('~'), 'BVRE-PS5'); os.makedirs(DATA, exist_ok=True)
else:
    HERE = os.path.dirname(os.path.abspath(__file__))
    ROOT = os.path.dirname(HERE)
    DATA = HERE
CONFIG = os.path.join(DATA, 'config.json')
VERSION = '1.2.1'
PORT = int(os.environ.get('PS5REC_PORT', '8790'))
PBREC = os.path.join(HERE, 'pbrec.py')
PBREC_CMD = [sys.executable, '--pbrec'] if FROZEN else [sys.executable, '-u', PBREC]   # the exe runs the receiver as a child of itself
PB_ELF = os.path.join(ROOT, 'payload', 'bin', 'PlayBridge_local.elf')        # streaming + recording on the console
AUTOREC_ELF = os.path.join(ROOT, 'payload', 'bin', 'ps5-recorder.elf')       # the PS5 menu entry (Payload Manager)
PB_REMOTE = '/data/pldmgr/payloads/playbridge/PlayBridge_local_%s.elf' % hashlib.sha256(open(PB_ELF, 'rb').read()).hexdigest()[:8]
MENU_DIR = '/data/pldmgr/payloads/ps5-recorder'
PS5_DIR = '/data/pbrec'    # console recordings: NAME.psav, next.txt (name), stop (ends it), status.txt (every 2 s)
# Rate-control files read by the payload. Written only when missing, so your own edits stay.
RC_PC = 'rate=70000000\nbudget=140000000\ninitial=8000000\nminqp=16\n'                       # stream to the PC (Wi-Fi friendly)
RC_LOCAL = 'rate=100000000\nbudget=200000000\ninitial=8000000\nminqp=6\nmaxqp=16\nframebudget=2031616\n'  # on the console: max quality
# 4K (experimental, untested): bigger frames, so a higher minimum quantizer keeps keyframes under the PS5's 2 MiB frame limit
RC_4K = 'rate=80000000\nbudget=160000000\ninitial=8000000\nminqp=14\nframebudget=2031616\n'
PRESETS = {  # resolution, codec, Mbit/s asked from PlayBridge (it accepts only a few values; the rc files above set the real target)
    '1440': ('1440', 'h264', 50),
    '1080': ('1080', 'h264', 30),
    '2160': ('2160', 'h264', 80),   # experimental: needs a 4K output; the console falls back to 1440p otherwise
}


def load_config():
    try: return json.load(open(CONFIG, encoding='utf-8'))
    except (OSError, ValueError): return {}


def save_config(**kw):
    c = load_config(); c.update(kw)
    try: json.dump(c, open(CONFIG, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    except OSError: pass


cfg = load_config()
PS5 = os.environ.get('PS5_IP') or cfg.get('ps5_ip') or ''
SAVE = cfg.get('save_dir') or os.path.join(os.path.expanduser('~'), 'Videos', 'BVRE-PS5')


def find_ffmpeg():
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return shutil.which('ffmpeg') or 'ffmpeg'


FF = find_ffmpeg()
NOWIN = getattr(subprocess, 'CREATE_NO_WINDOW', 0)


# ---- messages: the page translates them ({'k': key, 'a': args}) -------------------------------------------------------
def M(key, **args): return {'k': key, 'a': args}


class UErr(Exception):
    """An error with a translatable message."""
    def __init__(self, key, **args): super().__init__(key); self.msg = M(key, **args)


def emsg(e): return e.msg if isinstance(e, UErr) else M('error_detail', detail=str(e))


lock = threading.Lock()
st = {'state': 'idle', 'msg': M('ready'), 'file': '', 'start': 0.0, 'fps': 0.0, 'mbit': 0.0, 'frames': 0, 'preset': '1440',
      'ps5': '', 'target': 'pc', 'mb_ps5': 0, 'fetch': None}
proc = None
out_base = ''


def log(text, msg=None):
    print(time.strftime('%H:%M:%S'), text, flush=True)
    if msg is not None:
        with lock: st['msg'] = msg


def port_open(port, t=2):
    if not PS5: return False
    try:
        with socket.create_connection((PS5, port), timeout=t): return True
    except OSError: return False


# ---- finding the console ---------------------------------------------------------------------------------------------
def local_ipv4():
    ips = set()
    try:
        for a in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET): ips.add(a[4][0])
    except OSError: pass
    try:   # the address used to reach the outside = the real home network
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as u: u.connect(('8.8.8.8', 80)); ips.add(u.getsockname()[0])
    except OSError: pass
    return sorted(ips)


def home_ips():
    return [i for i in local_ipv4() if i.startswith(('192.168.', '10.'))]


def tailscale_ips():
    out = []
    for i in local_ipv4():
        a, b = int(i.split('.')[0]), int(i.split('.')[1])
        if a == 100 and 64 <= b <= 127: out.append(i)
    return out


def is_ps5(ip, t=0.6):
    """A jailbroken PS5 with an FTP server (2121) and the Payload Manager (8084)."""
    if not ip: return False
    for port in (2121, 8084):
        try:
            with socket.create_connection((ip, port), timeout=t): pass
        except OSError: return False
    return True


find_lock = threading.Lock()


def find_ps5():
    """Scans the PC's home networks (/24) for the console and remembers it. Returns its address or ''."""
    global PS5
    with find_lock:
        if is_ps5(PS5, 1.0): return PS5
        from concurrent.futures import ThreadPoolExecutor
        cands = []
        for ip in home_ips():
            net = ip.rsplit('.', 1)[0]
            cands += [f'{net}.{h}' for h in range(1, 255) if f'{net}.{h}' != ip]
        def probe(ip):
            try:
                with socket.create_connection((ip, 2121), timeout=0.5): return ip
            except OSError: return None
        found = ''
        with ThreadPoolExecutor(64) as ex:
            for ip in ex.map(probe, cands):
                if ip and is_ps5(ip, 1.0): found = ip; break
        if found:
            if found != PS5: print(time.strftime('%H:%M:%S'), 'PS5 found at', found, flush=True)
            PS5 = found; save_config(ps5_ip=found)
        return found


def set_ps5(ip):
    global PS5
    ip = (ip or '').strip()
    if not re.fullmatch(r'(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})', ip) or any(int(x) > 255 for x in ip.split('.')):
        return False, M('not_an_ip')
    PS5 = ip; save_config(ps5_ip=ip)
    print(time.strftime('%H:%M:%S'), 'PS5 address set by hand:', ip, flush=True)
    return True, (M('ps5_answers', ip=ip) if is_ps5(ip, 1.5) else M('ip_saved_no_answer'))


def ps5_ready():
    return is_ps5(PS5, 1.0) or bool(find_ps5())


# ---- console helpers (FTP on 2121, Payload Manager on 8084) ----------------------------------------------------------
def ftp_open():
    f = ftplib.FTP(); f.connect(PS5, 2121, timeout=10); f.login(); return f


def ftp_quit(f):
    try: f.quit()
    except ftplib.all_errors: pass


def ftp_files(f, d):
    """{name: size} of the files in d (LIST is parsed: some console FTP servers have no NLST)."""
    lines = []; out = {}
    try: f.cwd(d); f.retrlines('LIST', lines.append)
    except ftplib.all_errors: return out
    for l in lines:
        parts = l.split(None, 8)
        if len(parts) == 9 and l.startswith('-'):
            try: out[parts[8]] = int(parts[4])
            except ValueError: pass
    return out


def ftp_delete(f, path):
    try: f.delete(path)
    except ftplib.error_reply as e:   # some servers answer 226 instead of 250: still deleted
        if not str(e).startswith('2'): raise


def ftp_put(f, path, data):
    f.storbinary('STOR ' + path, io.BytesIO(data))


def ensure_rc_files(f):
    have = ftp_files(f, '/data')
    if 'playbridge-rc.txt' not in have: ftp_put(f, '/data/playbridge-rc.txt', RC_PC.encode())
    if 'playbridge-rc-local.txt' not in have: ftp_put(f, '/data/playbridge-rc-local.txt', RC_LOCAL.encode())
    if 'playbridge-rc-4k.txt' not in have: ftp_put(f, '/data/playbridge-rc-4k.txt', RC_4K.encode())


def ensure_playbridge():
    """PlayBridge listens on TCP 9076. If it is not running, upload it once and launch it through the Payload Manager."""
    if port_open(9076): return True
    log('Starting the capture on the PS5', M('starting_capture'))
    f = ftp_open()
    try:
        ensure_rc_files(f)
        try: size = f.size(PB_REMOTE)
        except ftplib.all_errors: size = None
        data = open(PB_ELF, 'rb').read()
        if size != len(data):
            for d in ('/data/pldmgr/payloads', '/data/pldmgr/payloads/playbridge'):
                try: f.mkd(d)
                except ftplib.all_errors: pass
            ftp_put(f, PB_REMOTE, data)
    finally: ftp_quit(f)
    r = urllib.request.Request(f'http://{PS5}:8084/loadpayload:{PB_REMOTE}', headers={'X-PLDMGR-Request': '1'})
    urllib.request.urlopen(r, timeout=15).read()
    for _ in range(20):
        time.sleep(1)
        if port_open(9076): return True
    return False


def install_menu_entry():
    """Adds 'Record on PS5 (start/stop)' to the console's Payload Manager list."""
    data = open(AUTOREC_ELF, 'rb').read()
    meta = {'name': 'BVRE-PS5: record on PS5 (start/stop)', 'filename': 'ps5-recorder.elf',
            'description': 'Run: starts recording the game on the PS5 itself after 6 seconds. Run again: stops it. '
                           'Fetch the files with BVRE-PS5 on your PC.',
            'version': '1.0', 'checksum': hashlib.sha256(data).hexdigest(), 'category': 'Tools', 'install_source': 'manual'}
    f = ftp_open()
    try:
        ensure_rc_files(f)
        for d in ('/data/pldmgr/payloads', MENU_DIR, PS5_DIR):
            try: f.mkd(d)
            except ftplib.all_errors: pass
        ftp_put(f, MENU_DIR + '/ps5-recorder.elf', data)
        ftp_put(f, MENU_DIR + '/ps5-recorder.elf.json', json.dumps(meta, indent=2).encode())
    finally: ftp_quit(f)


# ---- drop log ----------------------------------------------------------------------------------------------------------
MIN_PART = 30   # s: after a drop, continue into a new file only if the dropped part ran this long (a dead console must not loop)
DROPS = os.path.join(DATA, 'drops.log')
drops_lock = threading.Lock()
sess = {'t0': 0.0, 'drops': 0, 'stalls': 0, 'files': []}


def mmss(t):
    t = int(max(0, t)); h, m, s = t // 3600, t % 3600 // 60, t % 60
    return f'{h}:{m:02d}:{s:02d}' if h else f'{m:02d}:{s:02d}'


def drop_log(*lines):
    ts = time.strftime('%Y-%m-%d %H:%M:%S')
    with drops_lock, open(DROPS, 'a', encoding='utf-8') as f:
        for i, l in enumerate(lines): f.write((ts if i == 0 else ' ' * len(ts)) + '  ' + l + '\n')


def ps5_diag():
    """The console right after a drop: no ping = network; capture port still open = PlayBridge alive but silent."""
    try:
        cmd = ['ping', '-n', '1', '-w', '1000', PS5] if os.name == 'nt' else ['ping', '-c', '1', '-W', '1', PS5]
        r = subprocess.run(cmd, capture_output=True, text=True, errors='replace', timeout=5, creationflags=NOWIN)
        m = re.search(r'time[=<]\s*([\d.]+)\s*ms', r.stdout)
        ping = ('ping %s ms' % m.group(1)) if r.returncode == 0 and m else 'NO PING'
    except Exception: ping = 'ping not checked'
    out = [ping]
    for port, name in ((9076, 'capture'), (8084, 'payload manager'), (2121, 'ftp')):
        out.append('%s %d: %s' % (name, port, 'open' if port_open(port, 2) else 'closed'))
    return ' | '.join(out)


def ps5_capture_log():
    """PlayBridge's own log (/data/ps5screen-av3.txt, rewritten at each launch: read it BEFORE a relaunch)."""
    try:
        f = ftp_open(); b = io.BytesIO()
        try: f.retrbinary('RETR /data/ps5screen-av3.txt', b.write)
        finally: ftp_quit(f)
    except Exception as e: return ['PS5 capture log not readable: %s' % e]
    out = []
    for l in b.getvalue().decode('utf-8', 'replace').splitlines():
        if 'Send to the PC failed' in l: out.append('PS5: the PC did not take the stream for over 1 s, the console ended it (%s)' % l.strip())
        elif 'No video for 3 s' in l: out.append('PS5: no video for 3 s, the capture was reopened')
        elif 'Video error=' in l or 'Audio error=' in l or 'Video read=' in l: out.append('PS5: capture error: ' + l.strip())
        elif l.startswith('frames='):
            m = re.search(r'frames=(\d+).*?elapsed_us=(\d+).*?overruns=(\d+) errors=(\d+)', l)
            if m: out.append('PS5: session %s frames in %s, overruns %s, errors %s' % (m.group(1), mmss(int(m.group(2)) / 1e6), m.group(3), m.group(4)))
    return out or ['PS5: no reason found in the capture log']


def why(reason):
    if 'timed out' in reason: return 'the console stopped sending video (3 s without data)'
    if 'closed' in reason: return 'the console closed the connection'
    return reason


def sess_end(note=''):
    if not sess['t0']: return
    drop_log('END  %s, drops %d, stalls %d%s | %s' % (mmss(time.time() - sess['t0']), sess['drops'], sess['stalls'], note, ', '.join(sess['files'])))
    sess['t0'] = 0.0


# ---- recording to the PC -----------------------------------------------------------------------------------------------
def next_part(base):
    m = re.match(r'(.*)_part(\d+)$', base)
    stem, n = (m.group(1), int(m.group(2)) + 1) if m else (base, 2)
    while any(os.path.exists(f'{stem}_part{n}' + e) for e in ('.mkv', '.mp4', '.h264')): n += 1
    return f'{stem}_part{n}'


def reader(p, base, preset):
    """Follows one pbrec process. A drop nobody asked for starts the next part (NAME_part2.mp4 ...) right away."""
    global proc
    t0 = time.time(); cont = False; name = os.path.basename(base) + '.mp4'; last_disk = 0.0
    for line in p.stdout:
        line = line.rstrip()
        print('  pbrec:', line, flush=True)
        m = re.search(r'video (\d+) \(([\d.]+)/s\).*?([\d.]+) Mbit/s', line)
        drop = None
        with lock:
            cur = proc is p
            if cur and m: st['frames'], st['fps'], st['mbit'] = int(m.group(1)), float(m.group(2)), float(m.group(3))
            if cur and line.startswith('PS5:'): st['ps5'] = line[4:].strip()
            if cur and line.startswith('stopped:'):
                drop = line[8:].strip(); sess['drops'] += 1
                if st['state'] == 'recording' and time.time() - t0 >= MIN_PART:
                    cont = True; st['state'] = 'starting'; st['msg'] = M('drop_continue')
                else: st['msg'] = M('stream_drop', reason=drop)
            if cur and not cont and line.startswith('received'): st['state'] = 'muxing'; st['msg'] = M('muxing')
        sm = re.match(r'stall ([\d.]+) s at (\d+) s', line)
        if cur and sm:
            sess['stalls'] += 1
            drop_log('STALL  %s at %s: %s s without data from the PS5, recovered' % (name, mmss(int(sm.group(2))), sm.group(1)))
        dm = re.match(r'disk slow ([\d.]+) s at (\d+) s', line)
        if cur and dm and time.time() - last_disk >= 30:
            last_disk = time.time()
            drop_log('DISK  %s at %s: writing took %s s, the stream waited in RAM (nothing lost)' % (name, mmss(int(dm.group(2))), dm.group(1)))
        if line.startswith('peak RAM buffer'): drop_log('BUFFER  %s: %s' % (name, line))
        if drop is not None:
            args = (base, preset, drop, time.time() - t0, cont)
            if cont: threading.Thread(target=on_drop, args=args, daemon=True).start()
            else: on_drop(*args)
    p.wait()
    mp4 = base + '.mp4'
    ok = p.returncode == 0 and os.path.exists(mp4) and os.path.getsize(mp4) > 0
    if ok:   # the raw streams are inside the mp4 now
        raw = sum(os.path.getsize(base + e) for e in ('.h264', '.aac') if os.path.exists(base + e))
        if os.path.getsize(mp4) >= 0.95 * raw:
            for e in ('.h264', '.aac', '.vpts', '.apts'):
                try: os.remove(base + e)
                except OSError: pass
    else: drop_log('ERROR  %s was not muxed (raw files kept next to it)' % name)
    msg = M('saved', file=mp4) if ok else M('mux_failed')
    last = False
    with lock:
        if proc is p and not cont:
            st['state'] = 'idle'; st['msg'] = msg; proc = None; last = True
    if last: sess_end()
    print(time.strftime('%H:%M:%S'), 'saved' if ok else 'mux failed', mp4, flush=True)


def launch(base, preset):
    global proc, out_base
    if not ensure_playbridge(): raise UErr('capture_not_started')
    res, codec, mbps = PRESETS[preset]
    env = dict(os.environ, PS5REC_FFMPEG=FF, PS5REC_PB_ELF=PB_ELF)
    p = subprocess.Popen(PBREC_CMD + [base, '--host', PS5, '--res', res, '--codec', codec, '--mbps', str(mbps), '--container', 'mp4'],
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding='utf-8', errors='replace', creationflags=NOWIN, env=env)
    with lock:
        proc, out_base = p, base
        st.update(state='recording', file=base + '.mp4', start=time.time(), msg=M('recording_to', file=base + '.mp4'), frames=0, fps=0.0, mbit=0.0, target='pc')
    sess['files'].append(os.path.basename(base) + '.mp4')
    threading.Thread(target=reader, args=(p, base, preset), daemon=True).start()
    log('Recording: ' + base + '.mp4')


def on_drop(base, preset, reason, part_len, cont):
    global proc
    t_drop = time.time() - (3 if 'timed out' in reason else 0)
    d = ps5_diag(); time.sleep(1.5); cl = ps5_capture_log()
    nb = next_part(base) if cont else ''
    drop_log('DROP  %s at %s: %s' % (os.path.basename(base) + '.mp4', mmss(part_len), why(reason)), 'PS5 right after: ' + d, *cl,
             ('continuing in ' + os.path.basename(nb) + '.mp4') if cont else
             ('part shorter than %d s, not continuing' % MIN_PART if part_len < MIN_PART else 'the recording was being stopped'))
    if not cont: return
    time.sleep(1)
    for _ in range(8):   # let the old capture session end first
        if not port_open(9076, 1): break
        time.sleep(1)
    err = None
    for attempt in range(3):
        try:
            launch(nb, preset)
            drop_log('CONTINUED  %s, about %d s lost' % (os.path.basename(nb) + '.mp4', time.time() - t_drop)); return
        except Exception as e: err = e; time.sleep(3)
    with lock: st.update(state='idle', msg=M('continue_failed', error=str(err))); proc = None
    drop_log('NOT CONTINUED: %s' % err, 'PS5 now: ' + ps5_diag()); sess_end()


def start(name, preset):
    with lock:
        if st['state'] != 'idle': return M('already_recording')
        st.update(state='starting', msg=M('connecting'), frames=0, fps=0.0, mbit=0.0, ps5='', preset=preset)
    try:
        if not ps5_ready(): raise UErr('ps5_not_found')
        os.makedirs(SAVE, exist_ok=True)
        name = re.sub(r'[\\/:*?"<>|]+', '_', (name or '').strip()) or time.strftime('rec_%Y%m%d_%H%M%S')
        if not name.lower().startswith('rec_'): name = 'rec_' + name
        base = os.path.join(SAVE, name); n = 2
        while any(os.path.exists(base + e) for e in ('.mkv', '.mp4', '.h264')): base = os.path.join(SAVE, f'{name}_{n}'); n += 1
        sess.update(t0=time.time(), drops=0, stalls=0, files=[])
        launch(base, preset)
        drop_log('START  ' + os.path.basename(base) + '.mp4')
        return ''
    except Exception as e:
        m = M('start_failed', detail=emsg(e))
        with lock: st.update(state='idle', msg=m)
        log('start failed: %s' % e); return m


# ---- recording on the PS5 ----------------------------------------------------------------------------------------------
def ps5_status():
    try:
        f = ftp_open()
        try: b = io.BytesIO(); f.retrbinary('RETR ' + PS5_DIR + '/status.txt', b.write)
        finally: ftp_quit(f)
    except Exception: return None
    return dict(l.split('=', 1) for l in b.getvalue().decode('utf-8', 'replace').splitlines() if '=' in l)


def start_ps5(name, preset):
    with lock:
        if st['state'] != 'idle': return M('already_recording')
        st.update(state='starting', msg=M('ps5_starting'), target='ps5', frames=0, fps=0.0, mbit=0.0, mb_ps5=0, ps5='', preset=preset)
    try:
        if not ps5_ready(): raise UErr('ps5_not_found')
        name = re.sub(r'[^A-Za-z0-9_-]+', '_', (name or '').strip()).strip('_') or time.strftime('rec_%Y%m%d_%H%M%S')
        if not name.lower().startswith('rec_'): name = 'rec_' + name
        f = ftp_open()
        try:
            try: f.mkd(PS5_DIR)
            except ftplib.all_errors: pass
            for x in ('stop', 'status.txt'):
                try: ftp_delete(f, PS5_DIR + '/' + x)
                except ftplib.all_errors: pass
            names = set(ftp_files(f, PS5_DIR)); base, n = name, 2
            while name + '.psav' in names: name = f'{base}_{n}'; n += 1
            ftp_put(f, PS5_DIR + '/next.txt', name.encode())
        finally: ftp_quit(f)
        if not ensure_playbridge(): raise UErr('capture_not_started')
        res, codec, mbps = PRESETS[preset]
        word = {'1080': 4, '1440': 5, '2160': 6}[res] | (1 if codec == 'hevc' else 0) << 8 | (1 | 4) << 16   # OPTION_NOTIFY | OPTION_LOCAL
        s = socket.create_connection((PS5, 9076), timeout=5)
        s.sendall(struct.pack('<4sIII', b'PBO1', 60, mbps * 1_000_000, word)); time.sleep(0.3); s.close()
        for _ in range(40):
            time.sleep(0.5); ps = ps5_status()
            if ps and ps.get('name') == name and ps.get('state') == 'recording': break
        else: raise UErr('ps5_no_confirm', log=' / '.join(ps5_capture_log()))
        with lock: st.update(state='recording', file=name + '.psav', start=time.time(), msg=M('ps5_recording', name=name), ps5name=name)
        sess.update(t0=time.time(), drops=0, stalls=0, files=[name + '.psav (on the PS5)'])
        drop_log('START  on the PS5: ' + name + '.psav')
        threading.Thread(target=ps5_watch, args=(name,), daemon=True).start()
        log('Recording on the PS5: ' + name + '.psav'); return ''
    except Exception as e:
        m = M('start_failed', detail=emsg(e))
        with lock: st.update(state='idle', msg=m, target='pc')
        log('PS5 start failed: %s' % e); return m


def ps5_watch(name):
    misses = 0; stop_t = None
    while True:
        time.sleep(3)
        ps = ps5_status()
        with lock: state = st['state']
        if state == 'stopping' and stop_t is None: stop_t = time.time()
        if ps is None or ps.get('name') != name:
            misses += 1
            if misses == 20: log('PS5 not answering for a minute; the recording on the console goes on', M('ps5_not_answering'))
            if stop_t and time.time() - stop_t > 120:
                with lock: st.update(state='idle', msg=M('ps5_stop_unconfirmed'), target='pc')
                sess_end(' (stop not confirmed)'); return
            continue
        misses = 0
        el = int(ps.get('elapsed_ms', 0)) / 1000.0; by = int(ps.get('bytes', 0)); fr = int(ps.get('frames', 0))
        with lock:
            st['frames'] = fr; st['mb_ps5'] = round(by / 1e6)
            if el > 0: st['fps'] = round(fr / el, 1); st['mbit'] = round(by * 8 / el / 1e6, 1)
        if ps.get('state') in ('done', 'failed'):
            msg = M('ps5_saved', name=name, gb=round(by / 1e9, 1), dur=mmss(el)) if ps['state'] == 'done' else M('ps5_rec_failed', name=name, gb=round(by / 1e9, 1))
            if int(ps.get('overruns', 0)) or int(ps.get('waits', 0)) or int(ps.get('write_errors', 0)):
                drop_log('PS5  %s.psav: encoder overruns %s, disk waits %s, write errors %s' % (name, ps.get('overruns'), ps.get('waits'), ps.get('write_errors')))
            with lock: st.update(state='idle', msg=msg, target='pc')
            sess_end(); log('PS5 recording ended: ' + ps['state']); return


def ps5_list():
    if not is_ps5(PS5, 1.0) and not find_ps5(): raise UErr('ps5_not_found')
    f = ftp_open(); out = []
    try:
        for n, size in ftp_files(f, PS5_DIR).items():
            if n.endswith('.psav'): out.append({'name': n, 'mb': round(size / 1e6)})
        menu = 'ps5-recorder.elf' in ftp_files(f, MENU_DIR)
    finally: ftp_quit(f)
    return sorted(out, key=lambda x: x['name'], reverse=True), menu


def ps5_live():
    """A recording that runs on the console but was started there (the PS5 menu entry), not by this program."""
    with lock:
        if st['state'] != 'idle': return None
    ps = ps5_status()
    if not ps or ps.get('state') != 'recording': return None
    return {'name': ps.get('name', ''), 'elapsed': int(ps.get('elapsed_ms', 0)) / 1000.0, 'mb': round(int(ps.get('bytes', 0)) / 1e6)}


def ps5_stop_file():
    f = ftp_open()
    try: ftp_put(f, PS5_DIR + '/stop', b'')
    finally: ftp_quit(f)


def ps5_fetch(name):
    if not re.fullmatch(r'[A-Za-z0-9_-]+\.psav', name or ''): return M('no_such_recording')
    with lock:
        if st.get('fetch') and st['fetch'].get('phase') not in ('done', 'error'): return M('fetch_busy')
        st['fetch'] = {'name': name, 'phase': 'copy', 'done': 0, 'total': 0, 'mbps': 0.0}
    threading.Thread(target=_ps5_fetch, args=(name,), daemon=True).start()
    return ''


def _ps5_fetch(name):
    os.makedirs(SAVE, exist_ok=True)
    stem = name[:-5]; local = os.path.join(SAVE, name); part = local + '.part'
    try:
        f = ftp_open()
        try:
            f.voidcmd('TYPE I'); total = f.size(PS5_DIR + '/' + name) or 0
            with lock: st['fetch']['total'] = total
            have = os.path.getsize(part) if os.path.exists(part) else 0
            t0, got0 = time.time(), have
            with open(part, 'ab') as out:
                def chunk(b):
                    out.write(b)
                    with lock:
                        st['fetch']['done'] += len(b); dt = time.time() - t0
                        if dt > 1: st['fetch']['mbps'] = round((st['fetch']['done'] - got0) / dt / 1e6, 1)
                with lock: st['fetch']['done'] = have
                f.retrbinary('RETR ' + PS5_DIR + '/' + name, chunk, blocksize=1 << 20, rest=have or None)
        finally: ftp_quit(f)
        if os.path.getsize(part) != total: raise RuntimeError('copied %d of %d bytes' % (os.path.getsize(part), total))
        os.replace(part, local)
        base = os.path.join(SAVE, stem); n = 2
        while any(os.path.exists(base + e) for e in ('.mkv', '.mp4', '.h264')): base = os.path.join(SAVE, f'{stem}_{n}'); n += 1
        with lock: st['fetch']['phase'] = 'convert'
        r = subprocess.run(PBREC_CMD + [base, '--from-psav', local, '--container', 'mp4'], capture_output=True, text=True,
                           encoding='utf-8', errors='replace', creationflags=NOWIN, env=dict(os.environ, PS5REC_FFMPEG=FF, PS5REC_PB_ELF=PB_ELF))
        print(r.stdout[-2000:], flush=True)
        mp4 = base + '.mp4'
        if r.returncode != 0 or not os.path.exists(mp4) or os.path.getsize(mp4) == 0: raise RuntimeError('not muxed: ' + (r.stdout + r.stderr)[-300:])
        for e in ('.h264', '.hevc', '.aac', '.vpts', '.apts'):
            try: os.remove(base + e)
            except OSError: pass
        os.remove(local)   # the console keeps the original until it is deleted there
        with lock: st['fetch'].update(phase='done', file=mp4); st['msg'] = M('fetched', file=mp4)
        drop_log('FETCHED  %s -> %s' % (name, os.path.basename(mp4)))
    except Exception as e:
        with lock: st['fetch'].update(phase='error', error=str(e)); st['msg'] = M('fetch_failed', name=name, error=str(e))
        drop_log('ERROR  fetching %s: %s' % (name, e))


def ps5_delete(name):
    if not re.fullmatch(r'[A-Za-z0-9_-]+\.psav', name or ''): return M('no_such_recording')
    with lock:
        if st['state'] != 'idle' and st.get('ps5name') and name == st['ps5name'] + '.psav': return M('still_recording')
    f = ftp_open()
    try: ftp_delete(f, PS5_DIR + '/' + name)
    finally: ftp_quit(f)
    drop_log('DELETED ON THE PS5  ' + name)
    return ''


def stop():
    with lock:
        if st['state'] != 'recording': return M('not_recording')
        st['state'] = 'stopping'; st['msg'] = M('stopping')
        base = out_base; target = st.get('target')
    if target == 'ps5':
        err = None
        for attempt in range(5):   # Wi-Fi may hiccup: the stop file is tiny, just try again
            try: ps5_stop_file(); log('Stop (PS5)'); return ''
            except Exception as e: err = e; time.sleep(1)
        with lock: st['state'] = 'recording'; st['msg'] = M('stop_failed', error=str(err))
        return st['msg']
    open(base + '.stop', 'w').close()
    log('Stop'); return ''


# ---- watching recordings in the browser --------------------------------------------------------------------------------
REC_RE = re.compile(r'^rec_.*\.(mp4|mkv)$', re.I)


def inside_save(p):
    try: return os.path.commonpath([os.path.abspath(p), os.path.abspath(SAVE)]) == os.path.abspath(SAVE)
    except ValueError: return False


def recordings():
    out = []
    try:
        for f in os.listdir(SAVE):
            p = os.path.join(SAVE, f)
            if REC_RE.match(f) and os.path.isfile(p):
                out.append({'name': f, 'path': p, 'mb': round(os.path.getsize(p) / 1e6), 't': os.path.getmtime(p)})
    except OSError: pass
    return sorted(out, key=lambda x: -x['t'])[:20]


def open_folder(path):
    target = path if path and os.path.exists(path) else SAVE
    if os.name == 'nt':
        if os.path.isfile(target): subprocess.Popen(['explorer', '/select,', target])
        else: os.startfile(target)
    elif sys.platform == 'darwin': subprocess.Popen(['open', '-R', target] if os.path.isfile(target) else ['open', target])
    else: subprocess.Popen(['xdg-open', os.path.dirname(target) if os.path.isfile(target) else target])


def set_save_dir(path):
    global SAVE
    raw = (path or '').strip().strip('"')
    if len(raw) < 3: return False, M('need_folder')   # an empty field must not mean "the current folder"
    path = os.path.abspath(os.path.expanduser(raw))
    try: os.makedirs(path, exist_ok=True)
    except OSError as e: return False, M('error_detail', detail=str(e))
    SAVE = path; save_config(save_dir=path)
    return True, M('save_dir_set', path=path)


def status():
    with lock: s = dict(st)
    if s['state'] in ('recording', 'stopping'):
        s['elapsed'] = time.time() - s['start']
        raw = out_base + '.h264'
        s['mb'] = s['mb_ps5'] if s.get('target') == 'ps5' else (round(os.path.getsize(raw) / 1e6) if os.path.exists(raw) else 0)
    try: free = shutil.disk_usage(SAVE if os.path.isdir(SAVE) else os.path.expanduser('~')).free
    except OSError: free = 0
    s['free_gb'] = round(free / 1e9, 1); s['free_min'] = int(free / (PRESETS[s['preset']][2] * 1e6 / 8 * 1.03) / 60)
    s['save_dir'] = SAVE
    s['recordings'] = recordings(); s['presets'] = list(PRESETS); s['app'] = 'BVRE-PS5 ' + VERSION
    s['ps5_ip'] = PS5
    s['links'] = {'home': ['http://%s:%d' % (i, PORT) for i in home_ips()], 'tailscale': ['http://%s:%d' % (i, PORT) for i in tailscale_ips()]}
    return s


class H(BaseHTTPRequestHandler):
    timeout = 60   # an abandoned phone video stream must not keep a file open forever
    def log_message(self, *a): pass

    def send(self, code, body, ctype='application/json; charset=utf-8'):
        b = body if isinstance(body, bytes) else body.encode('utf-8')
        self.send_response(code); self.send_header('Content-Type', ctype); self.send_header('Content-Length', str(len(b)))
        self.send_header('Cache-Control', 'no-store'); self.end_headers(); self.wfile.write(b)

    def js(self, obj, code=200): return self.send(code, json.dumps(obj, ensure_ascii=False))

    def do_GET(self):
        u = urllib.parse.urlparse(self.path); q = urllib.parse.parse_qs(u.query)
        if u.path == '/': return self.send(200, open(os.path.join(HERE, 'index.html'), 'rb').read(), 'text/html; charset=utf-8')
        if u.path == '/api/status': return self.js(status())
        if u.path == '/api/findps5':
            ip = find_ps5(); return self.js({'ok': bool(ip), 'ip': ip, 'error': '' if ip else M('ps5_not_found')})
        if u.path == '/api/ps5list':
            try:
                items, menu = ps5_list(); return self.js({'ok': True, 'items': items, 'live': ps5_live(), 'menu': menu})
            except Exception as e: return self.js({'ok': False, 'error': emsg(e)})
        if u.path == '/drops':
            t = open(DROPS, encoding='utf-8').read() if os.path.exists(DROPS) else 'No drops yet.\n'
            return self.send(200, '\n'.join(t.splitlines()[-400:]) + '\n', 'text/plain; charset=utf-8')
        if u.path == '/media': return self.media(q.get('path', [''])[0], 'dl' in q)
        self.send(404, '{}')

    def media(self, path, download):
        """A recording with HTTP Range support (seeking; iPhone Safari needs it)."""
        if not (inside_save(path) and os.path.isfile(path)): return self.send(404, '{}')
        size = os.path.getsize(path); start, end = 0, size - 1; partial = False
        m = re.match(r'bytes=(\d*)-(\d*)', self.headers.get('Range', ''))
        if m and (m.group(1) or m.group(2)):
            partial = True
            if m.group(1): start = int(m.group(1)); end = int(m.group(2)) if m.group(2) else size - 1
            else: start = max(0, size - int(m.group(2)))
            end = min(end, size - 1)
            if start > end:
                self.send_response(416); self.send_header('Content-Range', f'bytes */{size}'); self.end_headers(); return
        self.send_response(206 if partial else 200)
        self.send_header('Content-Type', 'video/mp4' if path.lower().endswith('.mp4') else 'video/x-matroska')
        self.send_header('Accept-Ranges', 'bytes'); self.send_header('Content-Length', str(end - start + 1))
        if partial: self.send_header('Content-Range', f'bytes {start}-{end}/{size}')
        if download: self.send_header('Content-Disposition', "attachment; filename*=UTF-8''" + urllib.parse.quote(os.path.basename(path)))
        self.end_headers()
        try:
            with open(path, 'rb') as f:
                f.seek(start); left = end - start + 1
                while left > 0:
                    b = f.read(min(1 << 20, left))
                    if not b: break
                    self.wfile.write(b); left -= len(b)
        except (ConnectionError, OSError): pass

    def do_POST(self):
        u = urllib.parse.urlparse(self.path); q = urllib.parse.parse_qs(u.query); g = lambda k, d='': q.get(k, [d])[0]
        err = ''
        if u.path == '/api/start':
            pr = g('preset', '1440'); pr = pr if pr in PRESETS else '1440'
            err = (start_ps5 if g('target', 'pc') == 'ps5' else start)(g('name'), pr)
        elif u.path == '/api/stop': err = stop()
        elif u.path == '/api/ps5fetch': err = ps5_fetch(g('name'))
        elif u.path in ('/api/ps5stop', '/api/ps5delete', '/api/install_menu'):
            try:
                if u.path == '/api/ps5stop': ps5_stop_file()
                elif u.path == '/api/ps5delete': err = ps5_delete(g('name'))
                else: install_menu_entry()
            except Exception as e: err = emsg(e)
        elif u.path == '/api/setps5':
            ok, msg = set_ps5(g('ip')); return self.js({'ok': ok, 'msg': msg})
        elif u.path == '/api/savedir':
            ok, msg = set_save_dir(g('path')); return self.js({'ok': ok, 'msg': msg})
        elif u.path == '/api/open': open_folder(g('path'))
        else: return self.send(404, '{}')
        self.js({'ok': not err, 'error': err}, 200 if not err else 409)


if __name__ == '__main__' and sys.argv[1:2] == ['--pbrec']:   # BVRE-PS5.exe --pbrec ...: the receiver (pbrec.py) inside the exe
    sys.argv = [sys.argv[0]] + sys.argv[2:]
    sys.stdout.reconfigure(line_buffering=True)
    sys.path.insert(0, HERE)
    import pbrec
    pbrec.main()
    sys.exit(0)

class Server(ThreadingHTTPServer):
    # On Windows SO_REUSEADDR lets a second program bind the same port without an error, and the two then share the
    # requests. So no reuse there, and SO_EXCLUSIVEADDRUSE keeps others from binding over us.
    allow_reuse_address = sys.platform != 'win32'
    daemon_threads = True

    def server_bind(self):
        if sys.platform == 'win32' and hasattr(socket, 'SO_EXCLUSIVEADDRUSE'):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def running_bvre(port):
    """True if BVRE-PS5 already answers on this port (a second start then only opens its page)."""
    try:
        d = json.load(urllib.request.urlopen('http://127.0.0.1:%d/api/status' % port, timeout=2))
        return isinstance(d, dict) and str(d.get('app', '')).startswith('BVRE-PS5')
    except Exception:
        return False


def open_server():
    """(web server, port): PORT, or the next free port (up to +19) if another program uses it.
    (None, port) if BVRE-PS5 already runs on that port."""
    global PORT
    first = PORT
    for port in range(first, first + 20):
        try:
            srv = Server(('0.0.0.0', port), H)
        except OSError:
            if running_bvre(port): return None, port
            continue
        PORT = port
        return srv, port
    sys.exit('BVRE-PS5: ports %d-%d are all in use. Close the program that uses them, or set PS5REC_PORT.' % (first, first + 19))


if __name__ == '__main__':
    first_port = PORT
    srv, port = open_server()
    browser = '--no-browser' not in sys.argv
    if browser: import webbrowser
    if srv is None:
        print('BVRE-PS5 is already running: http://localhost:%d' % port)
        print('Opening its page. This window closes by itself.', flush=True)
        if browser: webbrowser.open('http://localhost:%d' % port)
        time.sleep(4); sys.exit(0)
    os.makedirs(SAVE, exist_ok=True)
    print('BVRE-PS5 %s is running.' % VERSION)
    if PORT != first_port: print('  Port %d is used by another program, so BVRE-PS5 uses port %d.' % (first_port, PORT))
    print('  On this PC:      http://localhost:%d' % PORT)
    for i in home_ips(): print('  From a phone:    http://%s:%d' % (i, PORT))
    print('Keep this window open while you record.\n', flush=True)
    if browser: threading.Timer(1.0, lambda: webbrowser.open('http://localhost:%d' % PORT)).start()
    threading.Thread(target=find_ps5, daemon=True).start()
    srv.serve_forever()
