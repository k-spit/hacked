#!/usr/bin/env python3
"""
Lightweight local Linux GUI for Redmi Note 8 (ginkgo / SM6125) Qualcomm EDL 9008.
Wraps local qualcomm/qdl and bkerler/edl (100% read-only diagnostic commands),
live USB monitoring, and endpoint probing.
"""
import datetime
import glob
import os
import queue
import signal
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import scrolledtext

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
EDL_WRAPPER = os.path.join(BASE_DIR, "edl")
QDL_BIN = os.path.join(BASE_DIR, "tools/qdl/build/qdl")
EDL_PY = os.path.join(BASE_DIR, "tools/edl-venv/bin/python")
RUN_DIR = os.path.join(BASE_DIR, "edl_gui_run")
LOG_FILE = os.path.join(BASE_DIR, "edl_gui.log")

PHONE_VIDS = {
    "05c6": "Qualcomm",
    "18d1": "Google/Fastboot/ADB",
    "2717": "Xiaomi",
    "0e8d": "MediaTek",
}

PROBE_SNIPPET = r"""
import struct, time, usb.core, usb.util

dev = usb.core.find(idVendor=0x05c6, idProduct=0x9008)
if not dev:
    print("NO 05c6:9008 DEVICE FOUND", flush=True)
    raise SystemExit(1)

print(f"Found 05c6:9008 bus={dev.bus} addr={dev.address} speed={dev.speed} product={dev.product}", flush=True)
try:
    if dev.is_kernel_driver_active(0):
        dev.detach_kernel_driver(0)
        print("Detached kernel driver from interface 0", flush=True)
except Exception as e:
    print(f"detach note: {e}", flush=True)

usb.util.claim_interface(dev, 0)
cfg = dev.get_active_configuration()
itf = cfg[(0, 0)]
epin = [e for e in itf if usb.util.endpoint_direction(e.bEndpointAddress) == usb.util.ENDPOINT_IN][0]
epout = [e for e in itf if usb.util.endpoint_direction(e.bEndpointAddress) == usb.util.ENDPOINT_OUT][0]

def drain(label, ms=1000):
    end = time.time() + ms / 1000.0
    got = b""
    while time.time() < end:
        try:
            d = bytes(epin.read(512, timeout=100))
            if d:
                print(f"  [{label}] RX {len(d)}B: {d[:64].hex()}", flush=True)
                got += d
        except usb.core.USBError as e:
            if e.errno != 110:
                print(f"  [{label}] RX ERR: {e}", flush=True)
                break
    if not got:
        print(f"  [{label}] RX: 0 bytes (timeout)", flush=True)
    return got

for name, bm, widx in [("dev", 0x80, 0), ("if0", 0x81, 0), ("ep81", 0x82, 0x81), ("ep01", 0x82, 0x01)]:
    try:
        st = bytes(dev.ctrl_transfer(bm, 0x00, 0, widx, 2, timeout=500))
        print(f"EP0 GET_STATUS({name}): {st.hex()} OK", flush=True)
    except Exception as e:
        print(f"EP0 GET_STATUS({name}) ERR: {e}", flush=True)

got = drain("initial Bulk IN", 1200)
if not got:
    hello_resp = struct.pack("<IIIIIIIIIIII", 2, 0x30, 2, 1, 0, 3, 0, 0, 0, 0, 0, 0)
    try:
        n = epout.write(hello_resp, timeout=1000)
        print(f"Bulk OUT HELLO_RESP(mode=3): WROTE {n}B OK!", flush=True)
        drain("after HELLO_RESP", 1200)
    except Exception as e:
        print(f"Bulk OUT HELLO_RESP ERR: {e}", flush=True)

usb.util.release_interface(dev, 0)
print("Probe complete.", flush=True)
"""


def scan_usb_phones():
    """Fast sysfs USB scan for Qualcomm / Xiaomi / Fastboot / ADB devices."""
    found = []
    for vpath in sorted(glob.glob("/sys/bus/usb/devices/*/idVendor")):
        d = os.path.dirname(vpath)
        try:
            vid = open(vpath).read().strip().lower()
            if vid not in PHONE_VIDS:
                continue
            pid = open(os.path.join(d, "idProduct")).read().strip().lower()
            bus = open(os.path.join(d, "busnum")).read().strip()
            dev = open(os.path.join(d, "devnum")).read().strip()
            speed = open(os.path.join(d, "speed")).read().strip()
            prod = ""
            ppath = os.path.join(d, "product")
            if os.path.exists(ppath):
                prod = open(ppath, errors="replace").read().strip()
            found.append({
                "vid": vid,
                "pid": pid,
                "bus": bus,
                "dev": dev,
                "speed": speed,
                "product": prod,
                "sysfs": os.path.basename(d),
                "vendor_name": PHONE_VIDS[vid],
            })
        except OSError:
            continue
    return found


class EdlGuiApp:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("Redmi Note 8 (ginkgo) — EDL 9008 Live Console")
        self.root.geometry("980x680")
        self.root.configure(bg="#11151c")

        self.proc = None
        self.proc_lock = threading.Lock()
        self.log_q = queue.Queue()
        self.last_usb_sig = None
        self.active_mode = None

        os.makedirs(os.path.join(RUN_DIR, "logs"), exist_ok=True)
        self._build_ui()
        self._log_line("GUI started. All actions here are 100% READ-ONLY (no flashing).", "info")
        self._log_line(f"Logs auto-saved to: {LOG_FILE}", "muted")

        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self._poll_usb()
        self._drain_queue()

    def _build_ui(self):
        # Top status banner
        self.banner_frame = tk.Frame(self.root, bg="#2b2f3a", padx=14, pady=12)
        self.banner_frame.pack(fill=tk.X, padx=12, pady=(12, 6))

        self.usb_label = tk.Label(
            self.banner_frame,
            text="NO PHONE DETECTED  (watching USB every 200 ms...)",
            font=("DejaVu Sans", 13, "bold"),
            fg="#e5e9f0",
            bg="#2b2f3a",
            anchor="w",
        )
        self.usb_label.pack(side=tk.LEFT, fill=tk.X, expand=True)

        self.state_badge = tk.Label(
            self.banner_frame,
            text="IDLE",
            font=("DejaVu Sans", 11, "bold"),
            fg="#e5e9f0",
            bg="#3b4252",
            padx=12,
            pady=4,
        )
        self.state_badge.pack(side=tk.RIGHT)

        # Checklist hint strip
        hint = tk.Label(
            self.root,
            text=(
                "Cold-boot sequence:  1) Battery plug off >5s  ->  "
                "2) Reconnect little battery plug (right of MB ribbon)  ->  "
                "3) Click an Arm button below  ->  "
                "4) Bridge 2 gold pads right of E2 & plug USB-C (hold 3-5s)"
            ),
            font=("DejaVu Sans", 9),
            fg="#9fb0c9",
            bg="#181e28",
            padx=10,
            pady=7,
            anchor="w",
            justify=tk.LEFT,
            wraplength=940,
        )
        hint.pack(fill=tk.X, padx=12, pady=(0, 8))

        # Button bar
        btn_frame = tk.Frame(self.root, bg="#11151c")
        btn_frame.pack(fill=tk.X, padx=12, pady=(0, 8))

        def mkbtn(parent, text, cmd, bg, fg="#ffffff"):
            b = tk.Button(
                parent,
                text=text,
                command=cmd,
                bg=bg,
                fg=fg,
                activebackground=bg,
                activeforeground=fg,
                font=("DejaVu Sans", 10, "bold"),
                relief=tk.FLAT,
                padx=12,
                pady=8,
                cursor="hand2",
            )
            b.pack(side=tk.LEFT, padx=(0, 8))
            return b

        self.btn_qdl = mkbtn(btn_frame, "Arm & Wait: qdl chipinfo (Fast Sahara)", self.run_qdl_chipinfo, "#2e7d32")
        self.btn_edl = mkbtn(btn_frame, "Arm & Wait: edl printgpt", self.run_edl_printgpt, "#1565c0")
        self.btn_probe = mkbtn(btn_frame, "Probe Live 9008", self.run_probe, "#6a1b9a")
        self.btn_adb = mkbtn(btn_frame, "Check ADB/Fastboot", self.run_adb_fb, "#455a64")
        self.btn_stop = mkbtn(btn_frame, "STOP", self.stop_running, "#c62828")

        # Secondary utility bar
        util_frame = tk.Frame(self.root, bg="#11151c")
        util_frame.pack(fill=tk.X, padx=12, pady=(0, 6))

        self.auto_scroll = tk.BooleanVar(value=True)
        tk.Checkbutton(
            util_frame,
            text="Auto-scroll",
            variable=self.auto_scroll,
            bg="#11151c",
            fg="#c8d3e3",
            selectcolor="#1d2430",
            activebackground="#11151c",
            activeforeground="#ffffff",
            font=("DejaVu Sans", 9),
        ).pack(side=tk.LEFT)

        tk.Button(
            util_frame, text="Copy Log", command=self.copy_log,
            bg="#263040", fg="#e5e9f0", relief=tk.FLAT, padx=10, pady=3, font=("DejaVu Sans", 9)
        ).pack(side=tk.RIGHT, padx=(6, 0))
        tk.Button(
            util_frame, text="Clear Log", command=self.clear_log,
            bg="#263040", fg="#e5e9f0", relief=tk.FLAT, padx=10, pady=3, font=("DejaVu Sans", 9)
        ).pack(side=tk.RIGHT)

        # Log console
        self.text = scrolledtext.ScrolledText(
            self.root,
            bg="#0b0e14",
            fg="#d8dee9",
            insertbackground="#ffffff",
            font=("DejaVu Sans Mono", 10),
            relief=tk.FLAT,
            padx=10,
            pady=8,
            state=tk.DISABLED,
        )
        self.text.pack(fill=tk.BOTH, expand=True, padx=12, pady=(0, 12))

        self.text.tag_config("info", foreground="#88c0d0")
        self.text.tag_config("ok", foreground="#a3be8c", font=("DejaVu Sans Mono", 10, "bold"))
        self.text.tag_config("warn", foreground="#ebcb8b", font=("DejaVu Sans Mono", 10, "bold"))
        self.text.tag_config("err", foreground="#ef6b73", font=("DejaVu Sans Mono", 10, "bold"))
        self.text.tag_config("usb", foreground="#81a1c1", font=("DejaVu Sans Mono", 10, "bold"))
        self.text.tag_config("muted", foreground="#6c7a91")

    def _set_state(self, text, bg="#3b4252", fg="#ffffff"):
        self.state_badge.config(text=text, bg=bg, fg=fg)

    def _log_line(self, msg: str, tag: str = None):
        ts = datetime.datetime.now().strftime("%H:%M:%S.%f")[:-3]
        line = f"[{ts}] {msg}\n"
        self.text.config(state=tk.NORMAL)
        if tag:
            self.text.insert(tk.END, line, tag)
        else:
            self.text.insert(tk.END, line)
        if self.auto_scroll.get():
            self.text.see(tk.END)
        self.text.config(state=tk.DISABLED)
        try:
            with open(LOG_FILE, "a", encoding="utf-8") as f:
                f.write(line)
        except OSError:
            pass

    def _poll_usb(self):
        phones = scan_usb_phones()
        sig = tuple((p["vid"], p["pid"], p["bus"], p["dev"], p["product"]) for p in phones)
        if sig != self.last_usb_sig:
            if not phones:
                self.banner_frame.config(bg="#2b2f3a")
                self.usb_label.config(
                    text="NO PHONE DETECTED  (watching USB every 200 ms...)",
                    bg="#2b2f3a",
                    fg="#c8d3e3",
                )
                if self.last_usb_sig is not None:
                    self._log_line("USB EVENT: Phone DISCONNECTED", "warn")
            else:
                p = phones[0]
                is_9008 = (p["vid"] == "05c6" and p["pid"] == "9008")
                bg = "#1b5e20" if is_9008 else "#8d5b00"
                title = "EDL 9008 CONNECTED" if is_9008 else f"{p['vendor_name'].upper()} DEVICE"
                desc = f"{title} — {p['vid']}:{p['pid']}  Bus {p['bus']} Dev {p['dev']} ({p['sysfs']}, {p['speed']}M)"
                if p["product"]:
                    desc += f"  [{p['product']}]"
                self.banner_frame.config(bg=bg)
                self.usb_label.config(text=desc, bg=bg, fg="#ffffff")
                self._log_line(f"USB EVENT: CONNECTED -> {desc}", "ok" if is_9008 else "usb")
            self.last_usb_sig = sig
        self.root.after(200, self._poll_usb)

    def _drain_queue(self):
        try:
            while True:
                item = self.log_q.get_nowait()
                kind = item[0]
                if kind == "log":
                    self._log_line(item[1], item[2])
                elif kind == "state":
                    self._set_state(item[1], item[2], item[3])
        except queue.Empty:
            pass
        self.root.after(50, self._drain_queue)

    def _start_cmd(self, title: str, cmd: list, cwd: str = RUN_DIR, filter_edl_spam: bool = False):
        self.stop_running(silent=True)
        self.active_mode = title
        self._log_line(f"=== {title} ===", "info")
        self._log_line("CMD: " + " ".join(cmd), "muted")
        self._set_state(f"ARMED: {title}", "#0277bd", "#ffffff")

        def worker():
            try:
                proc = subprocess.Popen(
                    cmd,
                    cwd=cwd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    bufsize=1,
                    preexec_fn=os.setsid,
                )
                with self.proc_lock:
                    self.proc = proc

                saw_hello = False
                for raw in iter(proc.stdout.readline, ""):
                    line = raw.rstrip("\r\n")
                    if not line:
                        continue
                    if filter_edl_spam:
                        s = line.strip()
                        if s in (".", "DeviceClass") or "Couldn't detect the device" in s:
                            continue
                        if s.startswith(".") and set(s) <= {"."}:
                            continue
                    low = line.lower()
                    tag = None
                    if (
                        "hello" in low and ("version" in low or "got " in low or "received" in low)
                    ) or "serial:" in low or "msm_id" in low or "pk_hash" in low or "wrote " in low:
                        tag = "ok"
                        saw_hello = True
                        self.log_q.put(("state", "SAHARA / RESPONSE OK!", "#2e7d32", "#ffffff"))
                    elif "device detected" in low or "waiting for" in low:
                        tag = "info"
                    elif "timed out" in low or "no hello" in low or "error" in low or "failed" in low or "err:" in low:
                        tag = "err"
                    self.log_q.put(("log", line, tag))

                rc = proc.wait()
                with self.proc_lock:
                    if self.proc is proc:
                        self.proc = None
                if saw_hello:
                    self.log_q.put(("state", f"DONE (OK, rc={rc})", "#2e7d32", "#ffffff"))
                elif rc == 0:
                    self.log_q.put(("state", "DONE (rc=0)", "#37474f", "#ffffff"))
                else:
                    self.log_q.put(("state", f"EXITED (rc={rc})", "#b71c1c", "#ffffff"))
                self.log_q.put(("log", f"--- {title} exited with code {rc} ---", "muted"))
            except Exception as e:
                self.log_q.put(("log", f"Launcher error: {e}", "err"))
                self.log_q.put(("state", "ERROR", "#b71c1c", "#ffffff"))

        threading.Thread(target=worker, daemon=True).start()

    def run_qdl_chipinfo(self):
        self._start_cmd(
            "qdl chipinfo (Read-Only Sahara Test)",
            ["sudo", "-n", QDL_BIN, "--debug", "chipinfo"],
            cwd=RUN_DIR,
            filter_edl_spam=False,
        )

    def run_edl_printgpt(self):
        os.makedirs(os.path.join(RUN_DIR, "logs"), exist_ok=True)
        self._start_cmd(
            "edl printgpt (Read-Only Sahara + GPT)",
            ["sudo", "-n", EDL_WRAPPER, "printgpt", "--debugmode", "--memory=emmc"],
            cwd=RUN_DIR,
            filter_edl_spam=True,
        )

    def run_probe(self):
        self._start_cmd(
            "Probe Live 9008 (EP0 + Bulk IN/OUT)",
            ["sudo", "-n", EDL_PY, "-c", PROBE_SNIPPET],
            cwd=RUN_DIR,
            filter_edl_spam=False,
        )

    def run_adb_fb(self):
        self._start_cmd(
            "Check ADB & Fastboot",
            ["bash", "-c", "echo '--- lsusb ---'; lsusb; echo '--- adb ---'; adb devices -l 2>&1 || true; echo '--- fastboot ---'; fastboot devices 2>&1 || true"],
            cwd=RUN_DIR,
            filter_edl_spam=False,
        )

    def stop_running(self, silent: bool = False):
        with self.proc_lock:
            proc = self.proc
            self.proc = None
        if proc is not None:
            try:
                pgid = os.getpgid(proc.pid)
                subprocess.run(["sudo", "-n", "kill", "-TERM", f"-{pgid}"], stderr=subprocess.DEVNULL)
                time.sleep(0.15)
                if proc.poll() is None:
                    subprocess.run(["sudo", "-n", "kill", "-KILL", f"-{pgid}"], stderr=subprocess.DEVNULL)
            except Exception:
                pass
            if not silent:
                self._log_line("Stopped active command.", "warn")
                self._set_state("STOPPED", "#455a64", "#ffffff")

    def clear_log(self):
        self.text.config(state=tk.NORMAL)
        self.text.delete("1.0", tk.END)
        self.text.config(state=tk.DISABLED)

    def copy_log(self):
        content = self.text.get("1.0", tk.END)
        self.root.clipboard_clear()
        self.root.clipboard_append(content)
        self._log_line("Copied log to clipboard.", "muted")

    def _on_close(self):
        self.stop_running(silent=True)
        self.root.destroy()


def main():
    root = tk.Tk()
    EdlGuiApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
