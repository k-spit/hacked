#!/usr/bin/env python3
"""
Lightweight local Web UI (http://127.0.0.1:8765) for Redmi Note 8 (ginkgo / SM6125)
Qualcomm EDL 9008 diagnostics. Pure Python stdlib, 100% read-only actions.
"""
import datetime
import glob
import json
import os
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

HOST = "127.0.0.1"
PORT = 18765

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
                "is_9008": (vid == "05c6" and pid == "9008"),
            })
        except OSError:
            continue
    return found


class Controller:
    def __init__(self):
        self.lock = threading.Lock()
        self.proc = None
        self.logs = []  # list of (seq, ts, level, text)
        self.seq = 0
        self.state_text = "IDLE"
        self.state_kind = "idle"  # idle | armed | ok | err
        self.phones = []
        self.last_sig = None

        os.makedirs(os.path.join(RUN_DIR, "logs"), exist_ok=True)
        self.add_log("Web dashboard started. All buttons are 100% READ-ONLY (no flashing).", "info")
        self.add_log(f"Auto-saving logs to {LOG_FILE}", "muted")

        t = threading.Thread(target=self._usb_watcher, daemon=True)
        t.start()

    def add_log(self, text: str, level: str = "normal"):
        ts = datetime.datetime.now().strftime("%H:%M:%S.%f")[:-3]
        with self.lock:
            self.seq += 1
            entry = {"seq": self.seq, "ts": ts, "level": level, "text": text}
            self.logs.append(entry)
            if len(self.logs) > 2000:
                self.logs = self.logs[-1500:]
        try:
            with open(LOG_FILE, "a", encoding="utf-8") as f:
                f.write(f"[{ts}] {text}\n")
        except OSError:
            pass

    def _usb_watcher(self):
        while True:
            phones = scan_usb_phones()
            sig = tuple((p["vid"], p["pid"], p["bus"], p["dev"], p["product"]) for p in phones)
            with self.lock:
                self.phones = phones
                prev = self.last_sig
                self.last_sig = sig
            if sig != prev:
                if not phones:
                    if prev is not None:
                        self.add_log("USB EVENT: Phone DISCONNECTED", "warn")
                else:
                    p = phones[0]
                    tag = "ok" if p["is_9008"] else "usb"
                    desc = (
                        f"{p['vid']}:{p['pid']} Bus {p['bus']} Dev {p['dev']} "
                        f"({p['sysfs']}, {p['speed']}M)"
                        + (f" [{p['product']}]" if p["product"] else "")
                    )
                    self.add_log(f"USB EVENT: CONNECTED -> {desc}", tag)
            time.sleep(0.2)

    def stop_running(self, silent: bool = False):
        with self.lock:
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
                self.add_log("Stopped active command.", "warn")
                with self.lock:
                    self.state_text = "STOPPED"
                    self.state_kind = "idle"

    def start_cmd(self, title: str, cmd: list, filter_edl_spam: bool = False):
        self.stop_running(silent=True)
        self.add_log(f"=== {title} ===", "info")
        self.add_log("CMD: " + " ".join(cmd), "muted")
        with self.lock:
            self.state_text = f"ARMED: {title}"
            self.state_kind = "armed"

        def worker():
            try:
                os.makedirs(os.path.join(RUN_DIR, "logs"), exist_ok=True)
                proc = subprocess.Popen(
                    cmd,
                    cwd=RUN_DIR,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    bufsize=1,
                    preexec_fn=os.setsid,
                )
                with self.lock:
                    self.proc = proc

                saw_ok = False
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
                    level = "normal"
                    if (
                        ("hello" in low and ("version" in low or "got " in low or "received" in low))
                        or "serial:" in low
                        or "msm_id" in low
                        or "pk_hash" in low
                        or "wrote " in low
                        or "chip serial" in low
                    ):
                        level = "ok"
                        saw_ok = True
                        with self.lock:
                            self.state_text = "SAHARA / RESPONSE OK!"
                            self.state_kind = "ok"
                    elif "device detected" in low or "waiting for" in low:
                        level = "info"
                    elif "timed out" in low or "no hello" in low or "error" in low or "failed" in low or "err:" in low:
                        level = "err"
                    self.add_log(line, level)

                rc = proc.wait()
                with self.lock:
                    if self.proc is proc:
                        self.proc = None
                    if saw_ok:
                        self.state_text = f"DONE (OK, rc={rc})"
                        self.state_kind = "ok"
                    elif rc == 0:
                        self.state_text = "DONE (rc=0)"
                        self.state_kind = "idle"
                    else:
                        self.state_text = f"EXITED (rc={rc})"
                        self.state_kind = "err"
                self.add_log(f"--- {title} exited with code {rc} ---", "muted")
            except Exception as e:
                self.add_log(f"Launcher error: {e}", "err")
                with self.lock:
                    self.state_text = "ERROR"
                    self.state_kind = "err"

        threading.Thread(target=worker, daemon=True).start()

    def clear_logs(self):
        with self.lock:
            self.logs = []

    def snapshot(self, since: int = 0):
        with self.lock:
            new_logs = [e for e in self.logs if e["seq"] > since]
            return {
                "phones": self.phones,
                "state_text": self.state_text,
                "state_kind": self.state_kind,
                "running": self.proc is not None,
                "seq": self.seq,
                "logs": new_logs,
            }


CTRL = Controller()

HTML_PAGE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>Redmi Note 8 (ginkgo) — EDL 9008 Live Console</title>
<style>
  :root {
    --bg: #0f131a;
    --panel: #171d27;
    --border: #273142;
    --text: #e5e9f0;
    --muted: #8b9bb4;
  }
  * { box-sizing: border-box; }
  body {
    margin: 0; padding: 18px;
    background: var(--bg); color: var(--text);
    font-family: system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;
    display: flex; flex-direction: column; height: 100vh; gap: 12px;
  }
  .banner {
    display: flex; align-items: center; justify-content: space-between; gap: 16px;
    padding: 16px 20px; border-radius: 10px;
    background: #232a36; border: 1px solid var(--border);
    transition: background 0.15s ease;
  }
  .banner.edl { background: #14532d; border-color: #22c55e; }
  .banner.other { background: #78350f; border-color: #f59e0b; }
  .usb-title { font-size: 19px; font-weight: 700; letter-spacing: 0.2px; }
  .usb-sub { font-size: 13px; color: rgba(255,255,255,0.82); margin-top: 3px; }
  .badge {
    padding: 8px 14px; border-radius: 8px; font-weight: 700; font-size: 13px;
    background: #334155; color: #fff; white-space: nowrap;
  }
  .badge.armed { background: #0284c7; animation: pulse 1.6s infinite; }
  .badge.ok { background: #16a34a; }
  .badge.err { background: #dc2626; }
  @keyframes pulse {
    0%, 100% { opacity: 1; }
    50% { opacity: 0.72; }
  }
  .steps {
    background: var(--panel); border: 1px solid var(--border); border-radius: 8px;
    padding: 10px 14px; font-size: 13px; color: #b8c7dc; line-height: 1.5;
  }
  .steps strong { color: #f8fafc; }
  .controls { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }
  button {
    border: none; border-radius: 7px; padding: 10px 15px;
    font-size: 13.5px; font-weight: 700; color: #fff; cursor: pointer;
    transition: filter 0.12s, transform 0.06s;
  }
  button:hover { filter: brightness(1.12); }
  button:active { transform: translateY(1px); }
  .btn-green { background: #16a34a; }
  .btn-blue { background: #2563eb; }
  .btn-purple { background: #7c3aed; }
  .btn-slate { background: #475569; }
  .btn-red { background: #dc2626; }
  .btn-ghost { background: #242d3d; color: #cbd5e1; font-weight: 600; padding: 7px 12px; font-size: 12.5px; }
  .spacer { flex: 1; }
  .console-wrap {
    flex: 1; min-height: 240px; display: flex; flex-direction: column;
    background: #090c10; border: 1px solid var(--border); border-radius: 10px;
    overflow: hidden;
  }
  .console-bar {
    display: flex; align-items: center; justify-content: space-between;
    padding: 6px 12px; background: #141923; border-bottom: 1px solid var(--border);
    font-size: 12px; color: var(--muted);
  }
  #log {
    flex: 1; overflow-y: auto; padding: 12px 14px;
    font-family: "JetBrains Mono", "DejaVu Sans Mono", ui-monospace, monospace;
    font-size: 13px; line-height: 1.48; white-space: pre-wrap; word-break: break-word;
  }
  .l-normal { color: #d8dee9; }
  .l-info { color: #7dd3fc; }
  .l-ok { color: #4ade80; font-weight: 700; }
  .l-warn { color: #fbbf24; font-weight: 700; }
  .l-err { color: #f87171; font-weight: 700; }
  .l-usb { color: #60a5fa; font-weight: 700; }
  .l-muted { color: #64748b; }
</style>
</head>
<body>
  <div id="banner" class="banner">
    <div>
      <div id="usb-title" class="usb-title">NO PHONE DETECTED</div>
      <div id="usb-sub" class="usb-sub">Watching USB every 200 ms...</div>
    </div>
    <div id="badge" class="badge">IDLE</div>
  </div>

  <div class="steps">
    <strong>Cold-boot sequence (100% read-only):</strong>
    1) Battery plug off &gt;5s (done) &rarr;
    2) <strong>Reconnect the little battery plug</strong> (right of <code>MB</code> ribbon; phone stays off) &rarr;
    3) Click <strong>Arm &amp; Wait: qdl chipinfo</strong> below &rarr;
    4) Bridge the <strong>2 gold pads right of E2</strong> with tweezers &amp; plug USB-C in (hold 3&ndash;5s, then release).
  </div>

  <div class="controls">
    <button class="btn-green" onclick="act('qdl_chipinfo')">Arm &amp; Wait: qdl chipinfo (Fast Sahara)</button>
    <button class="btn-blue" onclick="act('edl_printgpt')">Arm &amp; Wait: edl printgpt</button>
    <button class="btn-purple" onclick="act('probe')">Probe Live 9008</button>
    <button class="btn-slate" onclick="act('adb_fb')">Check ADB / Fastboot</button>
    <button class="btn-red" onclick="act('stop')">STOP</button>
    <div class="spacer"></div>
    <button class="btn-ghost" onclick="copyLog()">Copy Log</button>
    <button class="btn-ghost" onclick="clearLog()">Clear</button>
  </div>

  <div class="console-wrap">
    <div class="console-bar">
      <span>Live Output (auto-saved to <code>android/redmi-8/edl_gui.log</code>)</span>
      <label><input type="checkbox" id="autoscroll" checked /> Auto-scroll</label>
    </div>
    <div id="log"></div>
  </div>

<script>
let lastSeq = 0;
const logEl = document.getElementById('log');
const bannerEl = document.getElementById('banner');
const usbTitle = document.getElementById('usb-title');
const usbSub = document.getElementById('usb-sub');
const badgeEl = document.getElementById('badge');

async function act(name) {
  await fetch('/api/action', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({action: name})
  });
}

function clearLog() {
  logEl.innerHTML = '';
  act('clear');
}

function copyLog() {
  navigator.clipboard.writeText(logEl.innerText);
}

async function poll() {
  try {
    const r = await fetch('/api/status?since=' + lastSeq);
    const d = await r.json();

    if (!d.phones || d.phones.length === 0) {
      bannerEl.className = 'banner';
      usbTitle.textContent = 'NO PHONE DETECTED';
      usbSub.textContent = 'Watching USB every 200 ms...';
    } else {
      const p = d.phones[0];
      bannerEl.className = 'banner ' + (p.is_9008 ? 'edl' : 'other');
      usbTitle.textContent = p.is_9008
        ? 'EDL 9008 CONNECTED — 05c6:9008'
        : (p.vendor_name.toUpperCase() + ' DEVICE — ' + p.vid + ':' + p.pid);
      usbSub.textContent = `Bus ${p.bus} Dev ${p.dev} (${p.sysfs}, ${p.speed}M)` + (p.product ? `  •  ${p.product}` : '');
    }

    badgeEl.textContent = d.state_text;
    badgeEl.className = 'badge ' + (d.state_kind || 'idle');

    if (d.logs && d.logs.length > 0) {
      const frag = document.createDocumentFragment();
      for (const e of d.logs) {
        const div = document.createElement('div');
        div.className = 'l-' + (e.level || 'normal');
        div.textContent = `[${e.ts}] ${e.text}`;
        frag.appendChild(div);
        if (e.seq > lastSeq) lastSeq = e.seq;
      }
      logEl.appendChild(frag);
      if (document.getElementById('autoscroll').checked) {
        logEl.scrollTop = logEl.scrollHeight;
      }
    }
  } catch (e) {
    badgeEl.textContent = 'DISCONNECTED';
    badgeEl.className = 'badge err';
  }
  setTimeout(poll, 220);
}
poll();
</script>
</body>
</html>
"""


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        return  # keep stderr quiet

    def _send_json(self, obj, code=200):
        raw = json.dumps(obj).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path == "/":
            raw = HTML_PAGE.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
        elif parsed.path == "/api/status":
            qs = parse_qs(parsed.query)
            since = int(qs.get("since", ["0"])[0])
            self._send_json(CTRL.snapshot(since=since))
        else:
            self.send_error(404)

    def do_POST(self):
        if self.path != "/api/action":
            self.send_error(404)
            return
        length = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
        action = body.get("action", "")
        if action == "qdl_chipinfo":
            CTRL.start_cmd(
                "qdl chipinfo (Read-Only Sahara Test)",
                ["sudo", "-n", QDL_BIN, "--debug", "chipinfo"],
                filter_edl_spam=False,
            )
        elif action == "edl_printgpt":
            CTRL.start_cmd(
                "edl printgpt (Read-Only Sahara + GPT)",
                ["sudo", "-n", EDL_WRAPPER, "printgpt", "--debugmode", "--memory=emmc"],
                filter_edl_spam=True,
            )
        elif action == "probe":
            CTRL.start_cmd(
                "Probe Live 9008 (EP0 + Bulk IN/OUT)",
                ["sudo", "-n", EDL_PY, "-c", PROBE_SNIPPET],
                filter_edl_spam=False,
            )
        elif action == "adb_fb":
            CTRL.start_cmd(
                "Check ADB & Fastboot",
                [
                    "bash",
                    "-c",
                    "echo '--- lsusb ---'; lsusb; echo '--- adb ---'; adb devices -l 2>&1 || true; echo '--- fastboot ---'; fastboot devices 2>&1 || true",
                ],
                filter_edl_spam=False,
            )
        elif action == "stop":
            CTRL.stop_running(silent=False)
        elif action == "clear":
            CTRL.clear_logs()
        self._send_json({"ok": True})


def main():
    srv = ThreadingHTTPServer((HOST, PORT), Handler)
    print(f"EDL Web UI running at http://{HOST}:{PORT}", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
