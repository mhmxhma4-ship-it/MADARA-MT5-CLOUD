import os, json, time, hmac, shutil, subprocess, threading, urllib.request, logging
from pathlib import Path
from flask import Flask, request, jsonify

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")\nlog = logging.getLogger("madara-mt5-engine")\napp = Flask(__name__)
DATA = Path(os.environ.get("MADARA_ENGINE_DATA", "/data"))
BASE = DATA / "engine"
RUNTIME = Path(os.environ.get("MADARA_ENGINE_RUNTIME", "/tmp/madara-mt5-runtime"))
MASTER = RUNTIME / "master-prefix"
INSTALL = RUNTIME / "mt5setup.exe"
TERMINALS = RUNTIME / "terminals"
STATE = BASE / "state.json"
TOKEN = os.environ.get("MADARA_ENGINE_TOKEN", "")
LOCK = threading.RLock()
PROBE = {"status": "starting", "detail": "Worker booting"}

URLS = [
    "https://download.mql5.com/cdn/web/metaquotes.software.corp/mt5/mt5setup.exe",
    "https://download.terminal.free/cdn/web/metaquotes.ltd/mt5/mt5setup.exe",
]

def auth():
    supplied = request.headers.get("Authorization", "")
    return bool(TOKEN) and supplied.startswith("Bearer ") and hmac.compare_digest(supplied[7:].strip(), TOKEN)

@app.before_request
def protect():
    if request.path != "/health" and not auth():
        return jsonify({"error": "Unauthorized"}), 401

def download_installer():
    errors = []
    for url in URLS:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", "Referer": "https://www.metatrader5.com/"})
            with urllib.request.urlopen(req, timeout=45) as response, open(INSTALL, "wb") as target:
                total = 0
                while True:
                    chunk = response.read(262144)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > 100 * 1024 * 1024:
                        raise RuntimeError("Installer exceeds 100 MB limit")
                    target.write(chunk)
            if INSTALL.stat().st_size < 100000:
                raise RuntimeError("Installer download invalid")
            return url
        except Exception as exc:
            errors.append(str(exc))
            INSTALL.unlink(missing_ok=True)
    raise RuntimeError("Official MT5 download failed: " + " | ".join(errors))

def wine_env(prefix):
    env = os.environ.copy()
    env.update({"WINEPREFIX": str(prefix), "WINEARCH": "win64", "WINEDEBUG": "-all", "DISPLAY": os.environ.get("DISPLAY", ":99")})
    return env

def install_master():
    global PROBE
    with LOCK:
        RUNTIME.mkdir(parents=True, exist_ok=True)
        if (MASTER / "drive_c" / "MADARA_MT5" / "terminal64.exe").exists():
            PROBE = {"status": "ready", "detail": "MT5 terminal64.exe is installed and verified.", "path": str(MASTER / "drive_c" / "MADARA_MT5" / "terminal64.exe")}
            return
        PROBE = {"status": "installing", "detail": "Installing MT5 in runtime storage; persistent volume is reserved for compact state."}
        url = download_installer()
        env = wine_env(MASTER)
        PROBE = {"status": "installing", "stage": "wineboot", "detail": "Initializing isolated Wine prefix."}\n        log.info("Initializing Wine prefix at %s", MASTER)\n        boot = subprocess.run(["wineboot", "-u"], env=env, capture_output=True, text=True, timeout=300)
        if boot.returncode:
            raise RuntimeError("Wine initialization failed: " + (boot.stderr or boot.stdout)[-1000:])
        PROBE = {"status": "installing", "stage": "mt5_setup", "detail": "Running MT5 installer; this can take several minutes."}\n        timeout = int(os.environ.get("MT5_INSTALL_TIMEOUT", "1200"))\n        log.info("Starting MT5 setup with timeout=%s seconds", timeout)\n        try:\n            result = subprocess.run(["wine", str(INSTALL), "/auto", "/path:C:\\MADARA_MT5"], env=env, capture_output=True, text=True, timeout=timeout)\n        except subprocess.TimeoutExpired as exc:\n            log.error("MT5 setup timed out after %s seconds", timeout)\n            raise RuntimeError("MT5 setup timed out; installer did not finish. Check Wine/Xvfb resources and installer output.") from exc\n        log.info("MT5 setup process exited with code %s", result.returncode)\n        if result.returncode != 0:\n            raise RuntimeError("MT5 installer exited with code %s: %s" % (result.returncode, (result.stderr or result.stdout)[-1200:]))
        exe = MASTER / "drive_c" / "MADARA_MT5" / "terminal64.exe"
        if not exe.exists():
            found = list(MASTER.glob("drive_c/**/terminal64.exe"))
            if found:
                exe = found[0]
            else:
                raise RuntimeError("MT5 installer did not produce terminal64.exe: " + (result.stderr or result.stdout)[-1200:])
        PROBE = {"status": "ready", "detail": "MT5 installed and verified from official installer.", "path": str(exe), "installer": url}\n        log.info("MT5 installation verified: %s", exe)
        (BASE / "probe.json").write_text(json.dumps(PROBE))

def load_state():
    try:
        return json.loads(STATE.read_text())
    except Exception:
        return {}

def save_state(data):
    BASE.mkdir(parents=True, exist_ok=True)
    tmp = STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data))
    os.replace(tmp, STATE)

def clean_old_volume_runtime():
    # Remove the failed Wine prefix and installer from the 500 MB persistent volume.
    # MT5 runtime now lives on the container filesystem; /data stores only small state.
    old_prefix = BASE / "master-prefix"
    old_installer = BASE / "mt5setup.exe"
    old_terminals = BASE / "terminals"
    for path in (old_prefix, old_installer, old_terminals):
        try:
            if path.is_dir():
                shutil.rmtree(path, ignore_errors=True)
            else:
                path.unlink(missing_ok=True)
        except Exception:
            pass
    BASE.mkdir(parents=True, exist_ok=True)
    save_state({})  # PIDs from the previous container cannot be trusted after restart.
    RUNTIME.mkdir(parents=True, exist_ok=True)
    TERMINALS.mkdir(parents=True, exist_ok=True)

@app.get("/health")
def health():
    usage = shutil.disk_usage(RUNTIME if RUNTIME.exists() else Path("/tmp"))
    return jsonify({"status": "ok", "service": "MADARA MT5 ENGINE", "mt5": PROBE.get("status", "unknown"), "runtime_free_bytes": usage.free})

@app.get("/v1/engine/status")
def status():
    state = load_state()
    return jsonify({"engine": PROBE, "terminal_count": len(state), "terminals": [{"id": key, **{k: v for k, v in item.items() if k != "pid"}} for key, item in state.items()]})

@app.post("/v1/engine/probe")
def probe():
    global PROBE
    try:
        install_master()
        return jsonify(PROBE)
    except Exception as exc:
        PROBE = {"status": "failed", "detail": str(exc)[:1500]}
        return jsonify(PROBE), 503

@app.post("/v1/terminals")
def create_terminal():
    data = request.get_json(silent=True) or {}
    required = ("broker", "server", "login", "password", "account_type")
    missing = [key for key in required if not str(data.get(key, "")).strip()]
    if missing:
        return jsonify({"error": "Missing required fields", "fields": missing}), 400
    if data["account_type"] not in ("demo", "live"):
        return jsonify({"error": "account_type must be demo or live"}), 400
    try:
        install_master()
    except Exception as exc:
        return jsonify({"error": "MT5 engine unavailable", "detail": str(exc)[:500]}), 503
    tid = "mt5_" + str(int(time.time())) + "_" + os.urandom(3).hex()
    root = TERMINALS / tid
    prefix = root / "prefix"
    root.mkdir(parents=True, exist_ok=False)
    try:
        shutil.copytree(MASTER, prefix, dirs_exist_ok=True)
        env = wine_env(prefix)
        exe = next(prefix.glob("drive_c/**/terminal64.exe"), None)
        if not exe:
            raise RuntimeError("Installed MT5 executable missing in isolated prefix")
        cfg = root / "terminal.ini"
        cfg.write_text("[Common]\\nLogin=" + str(data["login"]) + "\\nPassword=" + str(data["password"]) + "\\nServer=" + str(data["server"]) + "\\nKeepPrivate=1\\nNewsEnable=0\\n")
        proc = subprocess.Popen(["wine", str(exe), "/portable", "/config:" + str(cfg)], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        time.sleep(3)
        if proc.poll() is not None:
            raise RuntimeError("MT5 process exited during startup")
        cfg.unlink(missing_ok=True)
        state = load_state()
        state[tid] = {"id": tid, "broker": str(data["broker"])[:100], "server": str(data["server"])[:120], "login": str(data["login"])[:80], "account_type": data["account_type"], "status": "starting", "pid": proc.pid, "created_at": int(time.time()), "path": str(root)}
        save_state(state)
        return jsonify({"id": tid, "status": "starting", "broker": state[tid]["broker"], "server": state[tid]["server"], "login": state[tid]["login"], "account_type": data["account_type"], "note": "Process started; broker authentication must still be verified."}), 201
    except Exception as exc:
        shutil.rmtree(root, ignore_errors=True)
        return jsonify({"error": "Terminal creation failed", "detail": str(exc)[:1000]}), 503

@app.get("/v1/terminals/<tid>")
def get_terminal(tid):
    state = load_state()
    item = state.get(tid)
    if not item:
        return jsonify({"error": "Terminal not found"}), 404
    alive = subprocess.run(["sh", "-c", "kill -0 " + str(int(item["pid"])) + " 2>/dev/null"], capture_output=True)
    item["status"] = "running" if alive.returncode == 0 else "stopped"
    state[tid] = item
    save_state(state)
    return jsonify({key: value for key, value in item.items() if key != "pid"})

@app.post("/v1/terminals/<tid>/restart")
def restart_terminal(tid):
    state = load_state()
    item = state.get(tid)
    if not item:
        return jsonify({"error": "Terminal not found"}), 404
    try:
        os.kill(int(item["pid"]), 15)
    except Exception:
        pass
    return jsonify({"id": tid, "status": "restart_requires_credentials", "note": "Restart is not enabled until secure credential handoff is integrated."}), 409

@app.delete("/v1/terminals/<tid>")
def stop_terminal(tid):
    state = load_state()
    item = state.get(tid)
    if not item:
        return jsonify({"error": "Terminal not found"}), 404
    try:
        os.kill(int(item["pid"]), 15)
    except Exception:
        pass
    shutil.rmtree(item.get("path", ""), ignore_errors=True)
    state.pop(tid, None)
    save_state(state)
    return jsonify({"id": tid, "stopped": True})

if __name__ == "__main__":
    clean_old_volume_runtime()
    def background_install():\n        time.sleep(2)\n        try:\n            install_master()\n        except Exception as exc:\n            log.exception("Background MT5 installation failed")\n            PROBE.update({"status": "failed", "detail": str(exc)[:1500]})\n    threading.Thread(target=background_install, daemon=True).start()
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "8080")))
