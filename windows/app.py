# TST PTZ_autotracking (Windows). Port of core features from Churchfront Video (Apache-2.0, see LICENSE/NOTICE).
import json, os, socket, struct, threading, time, tkinter as tk
from pathlib import Path
import ndi

NAME = "TST PTZ_autotracking"
CFG = Path(os.environ.get("APPDATA", str(Path.home()))) / NAME / "config.json"

class ATEM:
    def __init__(s):
        s.host, s.port, s.ready = "", 9910, False
        s.inputs, s.prg, s.pvw, s.ftb = {}, 0, 0, False
        s.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.sock.bind(("", 0)); s.sock.settimeout(0.3)
        s.session, s.local, s.last, s.seen = 0x53AB, 0, None, 0.0
        threading.Thread(target=s.run, daemon=True).start()
    def connect(s, host):
        s.host, s.ready, s.seen = host, False, 0.0
    def tx(s, data):
        try: s.sock.sendto(data, (s.host, s.port))
        except OSError: pass
    def run(s):
        while True:
            if s.host and time.time() - s.seen > 3:
                s.ready, s.session, s.local, s.last, s.seen = False, 0x53AB, 0, None, time.time()
                s.tx(bytes([0x10,0x14,0x53,0xAB,0,0,0,0,0,0x3A,0,0,1,0,0,0,0,0,0,0]))
            try: b = s.sock.recv(4096)
            except OSError: time.sleep(0.05); continue
            if len(b) >= 12: s.handle(b)
    def ack(s, rid):
        s.tx(struct.pack(">BBHH4xH", 0x80, 12, s.session, rid, 0))
    def handle(s, b):
        s.seen, flags, length = time.time(), b[0] >> 3, (b[0] & 7) << 8 | b[1]
        s.session, rid = struct.unpack(">H", b[2:4])[0], struct.unpack(">H", b[10:12])[0]
        if flags & 2: s.last = None; s.ack(rid); return
        if not flags & 1: return
        s.ack(rid)
        fresh = 1 if s.last is None else (rid - s.last) % 32768
        if not 0 < fresh < 16384: return
        s.last, off = rid, 12
        while off + 8 <= min(length, len(b)):
            n = struct.unpack(">H", b[off:off+2])[0]
            if n < 8: break
            s.apply(b[off+4:off+8], b[off+8:off+n]); off += n
    def apply(s, name, d):
        if name == b"InCm": s.ready = True
        elif name == b"InPr" and len(d) >= 26:
            s.inputs[d[0] << 8 | d[1]] = d[2:22].split(b"\0")[0].decode("utf-8", "replace")
        elif name == b"PrgI" and d[0] == 0: s.prg = d[2] << 8 | d[3]
        elif name == b"PrvI" and d[0] == 0: s.pvw = d[2] << 8 | d[3]
        elif name == b"FtbS" and d[0] == 0: s.ftb = bool(d[1] or d[2])
    def send(s, name, data):
        if not s.ready: return
        s.local = (s.local + 1) % 32768
        body = struct.pack(">H2x4s", 8 + len(data), name) + data
        s.tx(struct.pack(">HH6xH", 0x0800 | (12 + len(body)), s.session, s.local) + body)

class Camera:  # VISCA over IP (UDP 52381)
    def __init__(s): s.ip, s.rx, s.seq, s.sock = "", None, 0, socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    def cmd(s, *p):
        if not s.ip: return
        s.seq += 1; data = bytes(p)
        try: s.sock.sendto(struct.pack(">HHI", 0x0100, len(data), s.seq) + data, (s.ip, 52381))
        except OSError: pass
    def move(s, x, y, speed=8):
        if s.rx and s.rx.ptz("pan_tilt_speed", -x*speed/24, -y*speed/24): return
        s.cmd(0x81,1,6,1,speed,speed, {-1:1,0:3,1:2}[x], {-1:1,0:3,1:2}[y], 0xFF)
    def zoom(s, z):
        if s.rx and s.rx.ptz("zoom_speed", z*0.3): return
        s.cmd(0x81,1,4,7, {1:0x23,-1:0x33,0:0}[z], 0xFF)
    def focus(s):
        if s.rx and s.rx.ptz("auto_focus"): return
        s.cmd(0x81,1,4,0x18,1,0xFF)
    def preset(s, n, save=False):
        if s.rx and (s.rx.ptz("store_preset", n) if save else s.rx.ptz("recall_preset", n, 1.0)): return
        s.cmd(0x81,1,4,0x3F, 1 if save else 2, n, 0xFF)
    def stop(s): s.move(0,0); s.zoom(0)

class App:
    def __init__(s, root):
        s.root, s.atem, s.cam, s.tracking, s.video, s.frame = root, ATEM(), Camera(), False, 0, None
        try: cfg = json.loads(CFG.read_text())
        except (OSError, ValueError): cfg = {}
        root.title(NAME)
        top = tk.Frame(root); top.pack(padx=8, pady=8)
        s.fields = {}
        for i, (k, label) in enumerate([("atem","IP ATEM"), ("cam","IP kamera"), ("video","Sumber NDI / URL RTSP"), ("input","No. input kamera")]):
            tk.Label(top, text=label).grid(row=i, column=0, sticky="w")
            e = tk.Entry(top, width=45); e.insert(0, cfg.get(k, "")); e.grid(row=i, column=1); s.fields[k] = e
        pick = tk.Menubutton(top, text="Cari NDI", relief="raised"); pick.grid(row=2, column=2)
        menu = tk.Menu(pick, tearoff=0); pick.config(menu=menu)
        def fill():
            menu.delete(0, "end")
            for n in ndi.sources():
                menu.add_command(label=n, command=lambda n=n: (s.fields["video"].delete(0, "end"), s.fields["video"].insert(0, n)))
            if not ndi.lib: menu.add_command(label="Pasang NDI Tools dulu")
        menu.config(postcommand=fill)
        tk.Button(top, text="Sambungkan", command=s.apply).grid(row=4, column=1, sticky="e")
        s.status = tk.Label(root, font=("Segoe UI", 11, "bold")); s.status.pack()
        s.view = tk.Label(root); s.view.pack()
        s.sources = tk.Frame(root); s.sources.pack(pady=4); s.shown = None
        row = tk.Frame(root); row.pack(pady=4)
        for text, name in [("CUT", b"DCut"), ("FADE", b"DAut"), ("HITAM", b"FtbA")]:
            tk.Button(row, text=text, width=10, command=lambda n=name: s.switch(n)).pack(side="left", padx=4)
        pad = tk.Frame(root); pad.pack(pady=4)
        for text, r, c, x, y in [("▲",0,1,0,-1), ("◀",1,0,-1,0), ("▶",1,2,1,0), ("▼",2,1,0,1)]:
            s.hold(pad, text, r, c, lambda x=x, y=y: s.cam.move(x, y))
        s.hold(pad, "Zoom +", 0, 3, lambda: s.cam.zoom(1)); s.hold(pad, "Zoom −", 2, 3, lambda: s.cam.zoom(-1))
        tk.Button(pad, text="Fokus", width=7, command=s.cam.focus).grid(row=1, column=3)
        pre = tk.Frame(root); pre.pack(pady=4)
        tk.Label(pre, text="Preset (klik kanan = simpan)").pack(side="left")
        for n in range(1, 7):
            b = tk.Button(pre, text=n, width=3, command=lambda n=n: (s.untrack(), s.cam.preset(n-1))); b.pack(side="left")
            b.bind("<Button-3>", lambda e, n=n: s.cam.preset(n-1, True))
        s.track_btn = tk.Button(root, text="Lacak otomatis: MATI", command=s.toggle); s.track_btn.pack(pady=8)
        root.protocol("WM_DELETE_WINDOW", s.close)
        s.tick()
    def hold(s, parent, text, r, c, action):
        b = tk.Button(parent, text=text, width=7); b.grid(row=r, column=c)
        b.bind("<ButtonPress-1>", lambda e: (s.untrack(), action()))
        b.bind("<ButtonRelease-1>", lambda e: s.cam.stop())
    def apply(s):
        cfg = {k: e.get().strip() for k, e in s.fields.items()}
        CFG.parent.mkdir(parents=True, exist_ok=True); CFG.write_text(json.dumps(cfg))
        s.untrack(); s.cam.stop(); s.cam.rx = None; s.cam.ip = cfg["cam"]; s.atem.connect(cfg["atem"])
        s.video += 1; s.frame = None
        url = cfg["video"]
        if url and ("://" in url or ndi.lib):
            if "://" not in url: s.cam.rx = ndi.Receiver(url)
            threading.Thread(target=s.watch, args=(url, s.cam.rx, s.video), daemon=True).start()
    def switch(s, name):
        s.untrack(); s.cam.stop(); s.atem.send(name, bytes(4))
    def select(s, i):
        s.untrack(); s.cam.stop(); s.atem.send(b"CPvI", struct.pack(">BxH", 0, i))
    def toggle(s):
        if s.tracking: s.untrack()
        elif s.frame is not None: s.tracking = True; s.track_btn.config(text="Lacak otomatis: AKTIF")
    def untrack(s):
        if s.tracking: s.tracking = False; s.cam.stop(); s.track_btn.config(text="Lacak otomatis: MATI")
    def watch(s, url, rx, mine):
        import cv2
        hog = cv2.HOGDescriptor(); hog.setSVMDetector(cv2.HOGDescriptor_getDefaultPeopleDetector())
        cap, n, moving = rx or cv2.VideoCapture(url), 0, False
        while mine == s.video:
            ok, img = cap.read()
            if not ok:
                if moving: s.cam.stop(); moving = False
                s.frame = None; time.sleep(1)
                if not rx: cap.release(); cap = cv2.VideoCapture(url)
                continue
            img, n = cv2.resize(img, (480, 270)), n + 1
            if s.tracking and n % 4 == 0:
                boxes, _ = hog.detectMultiScale(img, winStride=(8, 8), scale=1.05)
                x = 0
                if len(boxes):
                    bx, by, w, h = max(boxes, key=lambda r: r[2] * r[3])
                    off = (bx + w / 2) / 480 - 0.5
                    x = 0 if abs(off) < 0.1 else (1 if off > 0 else -1)
                    cv2.rectangle(img, (bx, by), (bx + w, by + h), (0, 255, 0), 2)
                if s.tracking: s.cam.move(x, 0, 4); moving = x != 0
            s.frame = cv2.imencode(".ppm", img)[1].tobytes()
        cap.release()
    def tick(s):
        a = s.atem
        num = s.fields["input"].get().strip()
        if s.tracking and (s.frame is None or (num.isdigit() and a.prg != int(num) and a.pvw != int(num))): s.untrack()
        name = lambda i: a.inputs.get(i, "-")
        s.status.config(text=f"Siaran: {name(a.prg)}   Berikutnya: {name(a.pvw)}{'   [HITAM]' if a.ftb else ''}" if a.ready else "ATEM belum tersambung")
        ids = [i for i in sorted(dict(a.inputs)) if 0 < i <= 20]
        if ids != s.shown:
            s.shown = ids
            for w in s.sources.winfo_children(): w.destroy()
            for k, i in enumerate(ids):
                tk.Button(s.sources, text=name(i), width=12, command=lambda i=i: s.select(i)).grid(row=k // 5, column=k % 5)
        if s.frame:
            s.image = tk.PhotoImage(data=s.frame); s.view.config(image=s.image)
        s.root.after(100, s.tick)
    def close(s):
        s.tracking = False; s.video += 1; s.cam.stop(); s.root.destroy()

if __name__ == "__main__":
    root = tk.Tk(); App(root); root.mainloop()
