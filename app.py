import os
import shutil
import subprocess
from flask import Flask, jsonify

app = Flask(__name__)

def command_version(command):
    executable = shutil.which(command)
    if not executable:
        return {"available": False, "path": None, "version": None}
    try:
        result = subprocess.run([executable, "--version"], capture_output=True, text=True, timeout=5, check=False)
        output = (result.stdout or result.stderr).strip().splitlines()
        return {"available": True, "path": executable, "version": output[0] if output else "version unavailable"}
    except Exception as exc:
        return {"available": True, "path": executable, "error": str(exc)}

@app.get("/")
def index():
    return jsonify({"service": "MADARA MT5 CLOUD", "stage": "runtime-diagnostic", "mt5_terminal_ready": False, "message": "Infrastructure diagnostic only. MT5 terminal installation is not enabled yet."})

@app.get("/health")
def health():
    return jsonify({"status": "ok", "service": "madara-mt5-cloud"})

@app.get("/diagnostics")
def diagnostics():
    try:
        with open("/proc/meminfo", "r", encoding="utf-8") as file:
            memory = {}
            for line in file:
                if line.startswith(("MemTotal:", "MemAvailable:")):
                    key, value = line.split(":", 1)
                    memory[key] = value.strip()
    except Exception:
        memory = {}
    return jsonify({"service": "MADARA MT5 CLOUD", "stage": "runtime-diagnostic", "mt5_terminal_ready": False, "platform": os.uname().sysname, "architecture": os.uname().machine, "memory": memory, "wine": command_version("wine"), "xvfb": {"available": shutil.which("Xvfb") is not None, "path": shutil.which("Xvfb")}, "display": os.environ.get("DISPLAY"), "warning": "Wine availability does not prove that MT5 can run or remain stable. A separate demo-terminal test is required."})

if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8080"))
    app.run(host="0.0.0.0", port=port)
