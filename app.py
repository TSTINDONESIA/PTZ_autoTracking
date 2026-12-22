"""TST AUTO DETECTOR - deteksi orang, auto-tracking PTZ, dan switching untuk Windows."""
import json, socket, sys, threading, time, tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk

import cv2
from PIL import Image, ImageTk
from ultralytics import YOLO

BASE = Path(sys.executable if getattr(sys, "frozen", False) else __file__).parent
CFG = json.loads((BASE / "config.json").read_text(encoding="utf-8"))


BG = "#141518"


class Visca:
    """VISCA lewat UDP (port 52381, pakai header) atau TCP (port 5678)."""
    def __init__(self, c):
        self.ip, self.proto, self.seq, self.last = c.get("ptz_ip"), c.get("ptz_protocol", "udp"), 0, None
        self.port = c.get("ptz_port", 52381 if self.proto == "udp" else 5678)
        self.sock, self.lock = None, threading.Lock()

    def send(self, data):
        if not self.ip:
            return
        with self.lock:
            try:
                if self.proto == "udp":
                    if self.sock is None:
                        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                        self.sock.sendto(bytes.fromhex("020000010000000001"), (self.ip, self.port))
                    self.seq += 1
                    head = b"\x01\x00" + len(data).to_bytes(2, "big") + self.seq.to_bytes(4, "big")
                    self.sock.sendto(head + data, (self.ip, self.port))
                else:
                    if self.sock is None:
                        self.sock = socket.create_connection((self.ip, self.port), timeout=1)
                    self.sock.sendall(data)
            except OSError as e:
                print("PTZ error:", e)
                self.sock, self.last = None, None

    def move(self, x, y):
        """x, y dari -1..1. Positif = kanan / bawah."""
        ps, ts = max(1, min(24, round(abs(x) * 12))), max(1, min(20, round(abs(y) * 10)))
        pd = 3 if x == 0 else (2 if x > 0 else 1)
        td = 3 if y == 0 else (2 if y > 0 else 1)
        cmd = bytes([0x81, 1, 6, 1, ps, ts, pd, td, 0xFF])
        if cmd != self.last:
            self.last = cmd
            self.send(cmd)

    def stop(self):
        self.last = None
        self.move(0, 0)

    def preset(self, n, save=False):
        self.last = None
        self.send(bytes([0x81, 1, 4, 0x3F, 1 if save else 2, n, 0xFF]))

    def zoom(self, d):
        self.send(bytes([0x81, 1, 4, 7, {1: 0x23, -1: 0x33, 0: 0}[d], 0xFF]))


class Camera:
    def __init__(self, c):
        self.cfg, self.name, self.ptz = c, c["name"], Visca(c)
        self.frame, self.stamp, self.running = None, 0, True
        threading.Thread(target=self.read, daemon=True).start()

    def read(self):
        src = self.cfg["source"]
        cap = None
        while self.running:
            if cap is None or not cap.isOpened():
                cap = cv2.VideoCapture(src, cv2.CAP_DSHOW) if isinstance(src, int) else cv2.VideoCapture(src)
            ok, f = cap.read()
            if ok:
                self.frame, self.stamp = f, time.time()
            else:
                cap.release()
                cap = None
                time.sleep(1)
        if cap:
            cap.release()


class Switcher:
    def __init__(self):
        self.kind, self.dev = CFG.get("switcher", "none"), None

    def cut(self, cam, fade=False):
        try:
            if self.kind == "obs":
                if self.dev is None:
                    import obsws_python as obs
                    self.dev = obs.ReqClient(host=CFG["obs_host"], port=CFG["obs_port"],
                                             password=CFG["obs_password"], timeout=2)
                self.dev.set_current_scene_transition("Fade" if fade else "Cut")
                self.dev.set_current_program_scene(cam.cfg["obs_scene"])
            elif self.kind == "atem":
                if self.dev is None:
                    import PyATEMMax
                    d = PyATEMMax.ATEMMax()
                    d.connect(CFG["atem_ip"])
                    if not d.waitForConnection(infinite=False, timeout=3):
                        d.disconnect()
                        raise ConnectionError("ATEM tidak merespons")
                    self.dev = d
                if fade:
                    self.dev.setPreviewInputVideoSource(0, cam.cfg["atem_input"])
                    self.dev.execAutoME(0)
                else:
                    self.dev.setProgramInputVideoSource(0, cam.cfg["atem_input"])
            return True
        except Exception as e:
            self.dev = None
            messagebox.showerror("Switcher", str(e))
            return False

    def blackout(self, on):
        if self.kind == "none":
            return True
        if self.dev is None:
            messagebox.showerror("Switcher", "Tekan CUT dulu untuk menghubungkan switcher")
            return False
        if self.kind == "obs":   # butuh scene bernama "Black" di OBS
            cam = type("B", (), {"cfg": {"obs_scene": "Black"}})
            if on:
                self.before = self.dev.get_current_program_scene().current_program_scene_name
            elif getattr(self, "before", None):
                cam.cfg["obs_scene"] = self.before
            return self.cut(cam, True)
        self.dev.execFadeToBlackME(0)
        return True


class App:
    def __init__(self, root):
        self.root = root
        root.title("TST AUTO DETECTOR")
        self.cams = [Camera(c) for c in CFG["cameras"]]
        self.switcher, self.sel, self.running = Switcher(), 0, True
        self.track = tk.BooleanVar(value=False)
        self.tracking, self.box, self.crop = False, None, None
        self.model = YOLO("yolov8n.pt")

        self.prog, self.black, self.photo, self.imgs = None, False, None, {}
        root.configure(bg=BG)
        def panel(parent, **kw):
            return tk.Frame(parent, bg=BG, **kw)
        def btn(parent, text, cmd=None, color="#33363c", w=8, h=1):
            return tk.Button(parent, text=text, command=cmd, bg=color, fg="white", width=w, height=h,
                             activebackground="#555a63", activeforeground="white", relief="flat")
        top = panel(root); top.pack(padx=8, pady=8)
        screens = []
        for col, (title, color) in enumerate((("PREVIEW", "#3ddc5a"), ("PROGRAM", "#ff4b3e"))):
            tk.Label(top, text=title, bg=BG, fg=color).grid(row=0, column=col)
            box = tk.Frame(top, width=488, height=276, bg="black", highlightthickness=3, highlightbackground=color)
            box.grid(row=1, column=col, padx=4); box.pack_propagate(False)
            lab = tk.Label(box, bg="black", fg="white"); lab.pack(expand=True, fill="both")
            screens.append(lab)
        self.view, self.out = screens
        row = panel(root); row.pack()
        self.thumbs = []
        for i, cam in enumerate(self.cams):
            t = tk.Button(row, text=f"{i+1}. {cam.name}", compound="top", bg="#202226", fg="white",
                          relief="flat", command=lambda i=i: self.select(i))
            t.pack(side="left", padx=3); self.thumbs.append(t)
            root.bind(str(i + 1), lambda e, i=i: e.widget.winfo_toplevel() is root and self.select(i))
        low = panel(root); low.pack(padx=8, pady=8)

        shots = panel(low); shots.pack(side="left", padx=8)
        tk.Label(shots, text="SHOT (klik kanan = simpan)", bg=BG, fg="#aaa").grid(row=0, column=0, columnspan=4)
        for n in range(8):
            x = btn(shots, f"Shot {n+1}", lambda n=n: self.shot(n), h=3)
            x.grid(row=1 + n // 4, column=n % 4, padx=2, pady=2)
            x.bind("<Button-3>", lambda e, n=n: self.shot(n, True))

        joy = panel(low); joy.pack(side="left", padx=8)
        for text, key, x, y, r, c in (("\u25b2","Up",0,-1,0,1), ("\u25c0","Left",-1,0,1,0),
                                      ("\u25b6","Right",1,0,1,2), ("\u25bc","Down",0,1,2,1)):
            k = btn(joy, text, w=4, h=2); k.grid(row=r, column=c, padx=2, pady=2)
            k.bind("<ButtonPress-1>", lambda e, x=x, y=y: self.manual(x, y))
            k.bind("<ButtonRelease-1>", lambda e: self.cams[self.sel].ptz.stop())
            root.bind(f"<KeyPress-{key}>", lambda e, x=x, y=y: self.manual(x, y))
            root.bind(f"<KeyRelease-{key}>", lambda e: self.cams[self.sel].ptz.stop())
        for text, d, c in (("Zoom -", -1, 0), ("Zoom +", 1, 2)):
            z = btn(joy, text, w=6); z.grid(row=3, column=c)
            z.bind("<ButtonPress-1>", lambda e, d=d: self.cams[self.sel].ptz.zoom(d))
            z.bind("<ButtonRelease-1>", lambda e: self.cams[self.sel].ptz.zoom(0))
        self.speed = tk.DoubleVar(value=1.0)
        tk.Scale(joy, from_=0.25, to=2, resolution=0.05, orient="horizontal", variable=self.speed,
                 label="Kecepatan", bg=BG, fg="white", highlightthickness=0, length=170).grid(row=4, column=0, columnspan=3)

        right = panel(low); right.pack(side="left", padx=8)
        tk.Checkbutton(right, text="AUTO TRACKING", variable=self.track, command=self.toggle, indicatoron=False,
                       bg="#33363c", fg="white", selectcolor="#1f8f4a", width=22, height=2).grid(row=0, column=0, columnspan=2, pady=3)
        btn(right, "FADE", lambda: self.take(True), "#e8632b", 10, 3).grid(row=1, column=0, padx=2, pady=2)
        btn(right, "CUT", lambda: self.take(False), w=10, h=3).grid(row=1, column=1, padx=2, pady=2)
        btn(right, "BLACK", self.blackout, w=22, h=2).grid(row=2, column=0, columnspan=2)
        img = panel(root); img.pack()
        for text, code in (("WB Auto", (0x35, 0)), ("WB One Push", (0x35, 3)), ("Set WB", (0x10, 5)),
                           ("Exposure Auto", (0x39, 0)), ("Exposure Manual", (0x39, 3)),
                           ("Iris +", (0x0B, 2)), ("Iris -", (0x0B, 3))):
            btn(img, text, lambda c=code: self.cams[self.sel].ptz.send(bytes([0x81, 1, 4, *c, 0xFF])), w=13).pack(side="left", padx=2)
        btn(img, "SETUP", self.setup, "#2b5c8a").pack(side="left", padx=8)
        self.status = tk.Label(root, text="Siap", bg=BG, fg="#aaa"); self.status.pack(pady=4)
        self.pick = None
        self.view.bind("<Button-1>", self.click)
        root.protocol("WM_DELETE_WINDOW", self.close)
        threading.Thread(target=self.detect, daemon=True).start()
        self.draw()

    def setup(self):
        win = tk.Toplevel(self.root); win.title("Setup (config.json)")
        text = tk.Text(win, width=100, height=22); text.pack(padx=8, pady=8)
        text.insert("1.0", json.dumps(CFG, indent=2))
        def save():
            try:
                new = json.loads(text.get("1.0", "end"))
                if not new["cameras"] or any("name" not in c or "source" not in c for c in new["cameras"]):
                    raise ValueError("Setiap kamera perlu name dan source")
                (BASE / "config.json").write_text(json.dumps(new, indent=2), encoding="utf-8")
            except (ValueError, KeyError, TypeError, OSError) as e:
                messagebox.showerror("Setup", str(e), parent=win)
                return
            messagebox.showinfo("Setup", "Tersimpan. Tutup lalu buka lagi aplikasinya.", parent=win)
            win.destroy()
        tk.Button(win, text="Simpan", command=save).pack(pady=6)

    def take(self, fade):
        if self.switcher.cut(self.cams[self.sel], fade):
            self.prog, self.black = self.sel, False

    def blackout(self):
        if self.switcher.blackout(not self.black):
            self.black = not self.black

    def manual(self, x, y):
        focus = self.root.focus_get()
        if focus and focus.winfo_toplevel() is not self.root:
            return
        self.track.set(False)
        self.toggle()
        v = self.speed.get()
        self.cams[self.sel].ptz.move(x * v, y * v)

    def shot(self, n, save=False):
        if not save:
            self.track.set(False)
            self.toggle()
        self.cams[self.sel].ptz.preset(n, save)

    def click(self, e):
        cam = self.cams[self.sel]
        if cam.frame is None or not hasattr(self, "photo"):
            return
        h, w = cam.frame.shape[:2]
        pw, ph = self.photo.width(), self.photo.height()
        x = (e.x - (self.view.winfo_width() - pw) / 2) / pw
        y = (e.y - (self.view.winfo_height() - ph) / 2) / ph
        cx, cy, cw, ch = self.crop if self.crop and not cam.ptz.ip else (0, 0, w, h)
        self.pick = (cx + x * cw, cy + y * ch)
        self.track.set(True)
        self.toggle()

    def toggle(self):
        self.tracking = self.track.get()
        if not self.tracking:
            self.cams[self.sel].ptz.stop()
            self.box = self.crop = None

    def select(self, i):
        if i != self.sel:
            self.cams[self.sel].ptz.stop()
            self.sel, self.box, self.crop = i, None, None

    def detect(self):
        last, idx = None, None
        while self.running:
            i = self.sel
            cam = self.cams[i]
            if i != idx:
                last, idx = None, i
            if not self.tracking:
                idx = None
                time.sleep(0.1)
                continue
            if cam.frame is None or time.time() - cam.stamp > 1:
                cam.ptz.stop()
                self.box = None
                time.sleep(0.1)
                continue
            f = cam.frame
            h, w = f.shape[:2]
            boxes = self.model.predict(f, classes=[0], conf=0.45, verbose=False)[0].boxes.xyxy.tolist()
            if not self.tracking or i != self.sel:
                cam.ptz.stop()
                continue
            if not boxes:
                cam.ptz.stop()
                self.box = None
                continue
            pick, self.pick = self.pick, None
            if pick:          # orang yang diklik
                b = min(boxes, key=lambda b: abs((b[0]+b[2])/2 - pick[0]) + abs((b[1]+b[3])/2 - pick[1]))
            elif last is None:  # orang terbesar
                b = max(boxes, key=lambda b: (b[2]-b[0]) * (b[3]-b[1]))
            else:             # orang terdekat dengan posisi sebelumnya
                b = min(boxes, key=lambda b: abs((b[0]+b[2])/2 - last[0]) + abs(b[1] - last[1]))
            cx, top = (b[0]+b[2]) / 2, b[1]
            last, self.box = (cx, top), b
            ex, ey = cx / w - 0.5, top / h - 0.18  # sisakan ruang di atas kepala
            dead, gain = CFG.get("deadzone", 0.07), CFG.get("speed", 1.5) * self.speed.get()
            vx = 0 if abs(ex) < dead else max(-1, min(1, ex * gain))
            vy = 0 if abs(ey) < dead else max(-1, min(1, ey * gain))
            if cam.ptz.ip:
                cam.ptz.move(vx, vy)
            else:  # kamera tanpa PTZ: crop digital yang halus
                ch = h * 0.65
                cw = ch * w / h
                tx = min(max(cx - cw/2, 0), w - cw)
                ty = min(max(top - ch*0.18, 0), h - ch)
                px, py = self.crop[:2] if self.crop else (tx, ty)
                self.crop = (px + (tx-px)*0.2, py + (ty-py)*0.2, cw, ch)

    def picture(self, i, size, overlay=True):
        cam = self.cams[i]
        if cam.frame is None or time.time() - cam.stamp > 2:
            return None
        f = cam.frame.copy()
        if i == self.sel:
            box, crop = self.box, self.crop
            if box and overlay:
                cv2.rectangle(f, (int(box[0]), int(box[1])), (int(box[2]), int(box[3])), (255, 255, 255), 2)
            if crop and not cam.ptz.ip:
                x, y, cw, ch = map(int, crop)
                f = cv2.resize(f[y:y+ch, x:x+cw], (f.shape[1], f.shape[0]))
        img = Image.fromarray(cv2.cvtColor(f, cv2.COLOR_BGR2RGB))
        img.thumbnail(size)
        return ImageTk.PhotoImage(img)

    def show(self, key, widget, img, empty):
        self.imgs[key] = img
        widget.config(image=img or "", text="" if img else empty)

    def draw(self):
        self.photo = self.picture(self.sel, (482, 270))
        self.show("pre", self.view, self.photo, "Menunggu video...")
        live = None if self.prog is None or self.black else self.picture(self.prog, (482, 270), False)
        self.show("pgm", self.out, live, "BLACK" if self.black else "Tekan CUT atau FADE")
        for i, t in enumerate(self.thumbs):
            self.show(i, t, self.picture(i, (150, 84), False), f"{i+1}. {self.cams[i].name}")
            t.config(bg="#8a2a24" if i == self.prog else "#1f6b35" if i == self.sel else "#202226")
        self.status.config(text=f"Preview: {self.cams[self.sel].name}" + (" | TRACKING" if self.tracking else ""))
        self.root.after(50, self.draw)

    def close(self):
        self.running = self.tracking = False
        for c in self.cams:
            c.ptz.stop()
            c.running = False
        time.sleep(0.2)
        self.root.destroy()


if __name__ == "__main__":
    root = tk.Tk()
    App(root)
    root.mainloop()
