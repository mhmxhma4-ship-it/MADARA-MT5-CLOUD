import os, json, time, hmac, shutil, subprocess, threading, urllib.request, tempfile
from pathlib import Path
from flask import Flask, request, jsonify

app=Flask(__name__)
DATA=Path(os.environ.get("MADARA_ENGINE_DATA","/data"))
BASE=DATA/"engine"
MASTER=BASE/"master-prefix"
INSTALL=BASE/"mt5setup.exe"
STATE=BASE/"state.json"
TOKEN=os.environ.get("MADARA_ENGINE_TOKEN","")
LOCK=threading.RLock()
PROBE={"status":"starting","detail":"Worker booting"}

URLS=[
 "https://download.mql5.com/cdn/web/metaquotes.software.corp/mt5/mt5setup.exe",
 "https://download.terminal.free/cdn/web/metaquotes.ltd/mt5/mt5setup.exe",
]

def auth():
    supplied=request.headers.get("Authorization","")
    return bool(TOKEN) and supplied.startswith("Bearer ") and hmac.compare_digest(supplied[7:].strip(),TOKEN)

@app.before_request
def protect():
    if request.path!="/health" and not auth():
        return jsonify({"error":"Unauthorized"}),401

def download_installer():
    errors=[]
    for url in URLS:
        try:
            req=urllib.request.Request(url,headers={"User-Agent":"Mozilla/5.0","Referer":"https://www.metatrader5.com/"})
            with urllib.request.urlopen(req,timeout=45) as r, open(INSTALL,"wb") as f:
                total=0
                while True:
                    chunk=r.read(262144)
                    if not chunk: break
                    total+=len(chunk)
                    if total>100*1024*1024: raise RuntimeError("Installer exceeds 100 MB limit")
                    f.write(chunk)
            if INSTALL.stat().st_size<100000: raise RuntimeError("Installer download invalid")
            return url
        except Exception as e:
            errors.append(str(e))
            INSTALL.unlink(missing_ok=True)
    raise RuntimeError("Official MT5 download failed: "+" | ".join(errors))

def wine_env(prefix):
    env=os.environ.copy()
    env.update({"WINEPREFIX":str(prefix),"WINEARCH":"win64","WINEDEBUG":"-all","DISPLAY":os.environ.get("DISPLAY",":99")})
    return env

def install_master():
    global PROBE
    with LOCK:
        if (MASTER/"drive_c"/"MADARA_MT5"/"terminal64.exe").exists():
            PROBE={"status":"ready","detail":"MT5 terminal64.exe is installed and verified."}
            return
        PROBE={"status":"installing","detail":"Downloading and installing official MetaTrader 5."}
        BASE.mkdir(parents=True,exist_ok=True)
        url=download_installer()
        env=wine_env(MASTER)
        boot=subprocess.run(["wineboot","-u"],env=env,capture_output=True,text=True,timeout=120)
        if boot.returncode: raise RuntimeError("Wine initialization failed: "+(boot.stderr or boot.stdout)[-800:])
        result=subprocess.run(["wine",str(INSTALL),"/auto","/path:C:\\MADARA_MT5"],env=env,capture_output=True,text=True,timeout=300)
        exe=MASTER/"drive_c"/"MADARA_MT5"/"terminal64.exe"
        if not exe.exists():
            found=list(MASTER.glob("drive_c/**/terminal64.exe"))
            if found: exe=found[0]
            else: raise RuntimeError("MT5 installer did not produce terminal64.exe: "+(result.stderr or result.stdout)[-1000:])
        PROBE={"status":"ready","detail":"MT5 installed and verified from "+url,"path":str(exe)}
        (BASE/"probe.json").write_text(json.dumps(PROBE))

def load_state():
    try: return json.loads(STATE.read_text())
    except Exception: return {}

def save_state(data):
    tmp=STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data))
    os.replace(tmp,STATE)

@app.get("/health")
def health():
    return jsonify({"status":"ok","service":"MADARA MT5 ENGINE","mt5":PROBE.get("status","unknown")})

@app.get("/v1/engine/status")
def status():
    state=load_state()
    return jsonify({"engine":PROBE,"terminal_count":len(state),"terminals":[{"id":k,**{x:v for x,v in t.items() if x!="pid"}} for k,t in state.items()]})

@app.post("/v1/engine/probe")
def probe():
    try:
        install_master()
        return jsonify(PROBE)
    except Exception as e:
        PROBE={"status":"failed","detail":str(e)[:1500]}
        return jsonify(PROBE),503

@app.post("/v1/terminals")
def create_terminal():
    data=request.get_json(silent=True) or {}
    required=("broker","server","login","password","account_type")
    missing=[x for x in required if not str(data.get(x,"")).strip()]
    if missing: return jsonify({"error":"Missing required fields","fields":missing}),400
    if data["account_type"] not in ("demo","live"): return jsonify({"error":"account_type must be demo or live"}),400
    try: install_master()
    except Exception as e: return jsonify({"error":"MT5 engine unavailable","detail":str(e)[:500]}),503
    tid="mt5_"+str(int(time.time()))+"_"+os.urandom(3).hex()
    root=BASE/"terminals"/tid
    prefix=root/"prefix"
    root.mkdir(parents=True,exist_ok=False)
    try:
        shutil.copytree(MASTER,prefix,dirs_exist_ok=True)
        env=wine_env(prefix)
        exe=next(prefix.glob("drive_c/**/terminal64.exe"),None)
        if not exe: raise RuntimeError("Installed MT5 executable missing in isolated prefix")
        # MT5 reads account settings from this per-terminal configuration.
        cfg=root/"terminal.ini"
        cfg.write_text("[Common]\nLogin="+str(data["login"])+"\nPassword="+str(data["password"])+"\nServer="+str(data["server"])+"\nKeepPrivate=1\nNewsEnable=0\n")
        proc=subprocess.Popen(["wine",str(exe),"/portable","/config:"+str(cfg)],env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,start_new_session=True)
        time.sleep(3)
        if proc.poll() is not None: raise RuntimeError("MT5 process exited during startup")
        cfg.unlink(missing_ok=True)
        state=load_state()
        state[tid]={"id":tid,"broker":str(data["broker"])[:100],"server":str(data["server"])[:120],"login":str(data["login"])[:80],"account_type":data["account_type"],"status":"starting","pid":proc.pid,"created_at":int(time.time()),"path":str(root)}
        save_state(state)
        return jsonify({"id":tid,"status":"starting","broker":state[tid]["broker"],"server":state[tid]["server"],"login":state[tid]["login"],"account_type":state[tid]["account_type"],"note":"MT5 process started; broker authentication must be verified by terminal status."}),201
    except Exception as e:
        shutil.rmtree(root,ignore_errors=True)
        return jsonify({"error":"Terminal creation failed","detail":str(e)[:1000]}),503

@app.get("/v1/terminals/<tid>")
def get_terminal(tid):
    state=load_state()
    item=state.get(tid)
    if not item: return jsonify({"error":"Terminal not found"}),404
    proc=subprocess.run(["sh","-c","kill -0 "+str(int(item["pid"]))+" 2>/dev/null"],capture_output=True)
    item["status"]="running" if proc.returncode==0 else "stopped"
    state[tid]=item; save_state(state)
    return jsonify({k:v for k,v in item.items() if k!="pid"})

@app.post("/v1/terminals/<tid>/restart")
def restart_terminal(tid):
    state=load_state(); item=state.get(tid)
    if not item: return jsonify({"error":"Terminal not found"}),404
    try:
        os.kill(int(item["pid"]),15)
    except Exception: pass
    return jsonify({"id":tid,"status":"restart_requires_credentials","note":"Use delete and recreate to restart until encrypted credential handoff is connected."}),409

@app.delete("/v1/terminals/<tid>")
def stop_terminal(tid):
    state=load_state(); item=state.get(tid)
    if not item: return jsonify({"error":"Terminal not found"}),404
    try: os.kill(int(item["pid"]),15)
    except Exception: pass
    state.pop(tid,None); save_state(state)
    return jsonify({"id":tid,"stopped":True})

if __name__=="__main__":
    threading.Thread(target=lambda: (time.sleep(2),install_master()),daemon=True).start()
    app.run(host="0.0.0.0",port=int(os.environ.get("PORT","8080")))
