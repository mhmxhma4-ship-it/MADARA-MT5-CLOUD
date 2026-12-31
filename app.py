import os, hmac, time, platform, shutil, subprocess, json, tempfile, threading, urllib.request
from flask import Flask, jsonify, request, render_template_string

app = Flask(__name__)


# A one-time, credential-free feasibility probe. It installs the official MT5
# terminal into a temporary Wine prefix, verifies terminal64.exe, then removes
# the temporary files. No broker credentials are requested or stored.
PROBE_FILE = "/data/mt5_engine_probe.json" if os.path.isdir("/data") and os.access("/data", os.W_OK) else "/tmp/mt5_engine_probe.json"
PROBE_LOCK = threading.Lock()
PROBE_URLS = [
    "https://download.mql5.com/cdn/web/metaquotes.software.corp/mt5/mt5setup.exe",
    "https://download.terminal.free/cdn/web/metaquotes.ltd/mt5/mt5setup.exe",
]

def download_mt5_installer(destination):
    errors = []
    deadline = time.monotonic() + 75
    max_bytes = 100 * 1024 * 1024
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0 Safari/537.36",
        "Accept": "application/octet-stream,application/vnd.microsoft.portable-executable,*/*",
        "Referer": "https://www.metatrader5.com/",
    }
    for url in PROBE_URLS:
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=20) as response, open(destination, "wb") as output:
                while True:
                    if time.monotonic() > deadline:
                        raise TimeoutError("Installer download exceeded the 75-second total limit.")
                    chunk = response.read(256 * 1024)
                    if not chunk:
                        break
                    output.write(chunk)
                    if output.tell() > max_bytes:
                        raise RuntimeError("Installer download exceeded the 100 MB safety limit.")
            if os.path.getsize(destination) < 100_000:
                raise RuntimeError("Downloaded file is unexpectedly small.")
            return url
        except Exception as exc:
            errors.append(url + " -> " + str(exc))
            try:
                os.remove(destination)
            except OSError:
                pass
    raise RuntimeError("All official MetaQuotes installer URLs failed: " + " | ".join(errors))

def read_probe():
    try:
        with open(PROBE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if data.get("status") == "running":
            return {"status": "pending", "detail": "MT5 installation probe is not running in the API container. Run it in an isolated engine worker with a separate memory limit."}
        return data
    except Exception:
        return {"status": "not_started", "detail": "MT5 runtime probe has not run yet."}

def write_probe(data):
    try:
        tmp = PROBE_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f)
        os.replace(tmp, PROBE_FILE)
    except Exception:
        pass

def run_engine_probe(force=False):
    with PROBE_LOCK:
        existing = read_probe()
        if existing.get("status") == "passed":
            return
        if existing.get("status") == "running" and not force and time.time() - existing.get("started_at", 0) < 180:
            return
        write_probe({"status": "running", "started_at": int(time.time()), "detail": "Downloading the official MetaQuotes installer and testing Wine."})
        temp_root = tempfile.mkdtemp(prefix="madara-mt5-probe-")
        print("[MT5-PROBE] Started isolated MT5 installation test.", flush=True)
        try:
            wine = shutil.which("wine") or shutil.which("wine64")
            if not wine:
                raise RuntimeError("Wine executable was not found in the container.")
            if not shutil.which("Xvfb") or not os.environ.get("DISPLAY"):
                raise RuntimeError("Xvfb or DISPLAY is unavailable.")
            display_socket = "/tmp/.X11-unix/X" + os.environ.get("DISPLAY", ":99").lstrip(":").split(".")[0]
            for _ in range(20):
                if os.path.exists(display_socket):
                    break
                time.sleep(0.5)
            if not os.path.exists(display_socket):
                raise RuntimeError("Xvfb display did not become ready.")
            installer = os.path.join(temp_root, "mt5setup.exe")
            installer_source = download_mt5_installer(installer)
            print("[MT5-PROBE] Installer downloaded from " + installer_source + ".", flush=True)
            env = os.environ.copy()
            env.update({"WINEPREFIX": os.path.join(temp_root, "wineprefix"), "WINEARCH": "win64", "WINEDEBUG": "-all", "DISPLAY": os.environ.get("DISPLAY", ":99")})
            print("[MT5-PROBE] Initializing isolated 64-bit Wine prefix.", flush=True)
            boot = subprocess.run(["wineboot", "-u"], env=env, capture_output=True, text=True, timeout=60)
            if boot.returncode != 0:
                tail = (boot.stderr or boot.stdout or "wineboot failed")[-1200:]
                raise RuntimeError("Wine prefix initialization failed: " + tail)
            print("[MT5-PROBE] Wine prefix ready; launching MetaTrader installer.", flush=True)
            try:
                result = subprocess.run([wine, installer, "/auto", "/path:C:\\MADARAProbe"], env=env, capture_output=True, text=True, timeout=120)
            except subprocess.TimeoutExpired as exc:
                tail = ((exc.stderr or exc.stdout or b"").decode("utf-8", "replace") if isinstance(exc.stderr or exc.stdout, bytes) else (exc.stderr or exc.stdout or ""))[-1200:]
                raise RuntimeError("MetaTrader installer timed out after 120 seconds. " + tail)
            expected = os.path.join(env["WINEPREFIX"], "drive_c", "MADARAProbe", "terminal64.exe")
            found = expected if os.path.isfile(expected) else None
            if not found:
                for root, dirs, files in os.walk(env["WINEPREFIX"]):
                    if "terminal64.exe" in files:
                        found = os.path.join(root, "terminal64.exe")
                        break
            if not found:
                tail = (result.stderr or result.stdout or "Installer did not create terminal64.exe")[-1200:]
                raise RuntimeError("MT5 installer verification failed (exit " + str(result.returncode) + "): " + tail)
            write_probe({"status": "passed", "finished_at": int(time.time()), "detail": "Official MT5 installer downloaded from " + installer_source + ", installed under Wine at " + found.replace(env["WINEPREFIX"], "<wineprefix>") + ", and terminal64.exe was verified. Broker login and 24-hour stability are not yet tested."})
            print("[MT5-PROBE] PASS: terminal64.exe verified.", flush=True)
        except Exception as e:
            detail = str(e)[:1600]
            write_probe({"status": "failed", "finished_at": int(time.time()), "detail": detail})
            print("[MT5-PROBE] FAILED: " + detail, flush=True)
        finally:
            shutil.rmtree(temp_root, ignore_errors=True)

def start_engine_probe():
    state = read_probe()
    if state.get("status") in ("not_started", "failed") or (state.get("status") == "running" and time.time() - state.get("started_at", 0) > 600):
        threading.Thread(target=run_engine_probe, name="mt5-engine-probe", daemon=True).start()

HTML = """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="theme-color" content="#080d0b"><title>MADARA MT5 CLOUD</title><style>
:root{--bg:#080d0b;--line:#203329;--g:#49e58c;--m:#91a69a;--a:#e8b65b;--r:#ff6677}*{box-sizing:border-box}body{margin:0;background:radial-gradient(ellipse at 70% -10%,#153323,transparent 35%),var(--bg);color:#eaf4ed;font:14px system-ui}.side{position:fixed;inset:0 auto 0 0;width:230px;background:#09110d;border-right:1px solid var(--line);padding:24px 15px}.brand{font-weight:900;letter-spacing:2px}.brand b{color:var(--g)}.sub{font-size:10px;letter-spacing:2px;color:var(--m);margin:7px 0 28px}.navlabel{font-size:10px;color:#60776a;letter-spacing:2px;margin:22px 10px 8px}.nav button{display:block;width:100%;text-align:left;background:none;border:0;color:#a6b8ac;padding:12px;border-radius:8px;margin:3px 0;cursor:pointer}.nav button.active,.nav button:hover{background:#14271b;color:var(--g)}.main{margin-left:230px;padding:28px;max-width:1450px}.top{display:flex;justify-content:space-between;align-items:center;margin-bottom:26px}.eyebrow{color:var(--g);font-size:10px;letter-spacing:2px}h1{font-size:25px;margin:7px 0}.status,.pill{font-size:10px;border-radius:20px;padding:7px 10px;background:#14291c;color:var(--g);border:1px solid #28533a}.grid{display:grid;grid-template-columns:repeat(3,1fr);gap:13px}.card{background:linear-gradient(145deg,#111d16,#0c1310);border:1px solid var(--line);border-radius:13px;padding:18px;min-width:0}.metric{font-size:25px;font-weight:800;margin:12px 0 4px}.muted{color:var(--m)}.small{font-size:11px}.section{margin-top:20px}.cols{display:grid;grid-template-columns:1.2fr 1fr;gap:14px}.head{display:flex;justify-content:space-between;align-items:center;margin-bottom:12px}.head h2,.card h2{font-size:15px;margin:0}.page{display:none}.page.active{display:block}.notice{padding:13px;border:1px solid #59451e;background:#211b0d;color:#ddc27c;border-radius:9px;font-size:12px;line-height:1.6}.row{display:flex;justify-content:space-between;gap:12px;padding:13px 0;border-bottom:1px solid var(--line);font-size:12px}.api{padding:13px 0;border-bottom:1px solid var(--line)}.method{color:var(--g);font-weight:bold;margin-right:10px}.code{font:12px ui-monospace,monospace;color:#c1d4c7;overflow-wrap:anywhere}.log{font:12px ui-monospace,monospace;white-space:pre-wrap;line-height:1.8;color:#a6bea9}.btn{background:#153121;color:var(--g);border:1px solid #28533a;padding:9px 13px;border-radius:8px;cursor:pointer}.btn:disabled{opacity:.4}@media(max-width:850px){.side{width:64px;padding:18px 7px}.brand{font-size:0;text-align:center}.brand b{font-size:16px}.sub,.navlabel{display:none}.nav button{font-size:0;text-align:center;padding:14px 2px}.nav button:first-letter{font-size:16px}.main{margin-left:64px;padding:18px 12px}.grid,.cols{grid-template-columns:1fr}.top{align-items:flex-start;gap:8px}.status{font-size:9px}}
</style></head><body><aside class="side"><div class="brand">MADARA <b>MT5</b></div><div class="sub">CLOUD TERMINAL API</div><nav class="nav"><div class="navlabel">CONTROL</div><button class="active" data-page="overview">◈ &nbsp; Overview</button><button data-page="terminals">▣ &nbsp; Terminals</button><button data-page="api">⌁ &nbsp; API Reference</button><button data-page="logs">▤ &nbsp; Diagnostics</button><div class="navlabel">SERVICE</div><button data-page="settings">⚙ &nbsp; Configuration</button></nav></aside><main class="main"><header class="top"><div><div class="eyebrow">MADARA CLOUD / <span id="crumb">OVERVIEW</span></div><h1 id="title">Overview</h1></div><div class="status">● API ONLINE · ENGINE PENDING</div></header>
<section class="page active" id="overview"><div class="grid"><div class="card"><div class="muted small">API SERVICE</div><div class="metric" style="color:var(--g)">ONLINE</div><div class="muted small">Railway HTTP service</div></div><div class="card"><div class="muted small">MT5 TERMINAL ENGINE</div><div class="metric" style="color:var(--a)">PENDING</div><div class="muted small">Wine / MT5 validation required</div></div><div class="card"><div class="muted small">TERMINAL INSTANCES</div><div class="metric">0</div><div class="muted small">No live terminal sessions yet</div></div></div><div class="section cols"><div class="card"><div class="head"><h2>Infrastructure status</h2><button class="btn" onclick="refresh()">Refresh</button></div><div class="row"><span class="muted">REST API</span><span style="color:var(--g)">Available</span></div><div class="row"><span class="muted">Persistent storage</span><span id="db" class="muted">Checking</span></div><div class="row"><span class="muted">Wine</span><span id="wine" class="muted">Checking</span></div><div class="row"><span class="muted">Xvfb</span><span id="xvfb" class="muted">Checking</span></div><div class="row"><span class="muted">MT5 executable</span><span style="color:var(--r)">Not validated</span></div></div><div class="card"><h2>Service purpose</h2><p class="muted">This service is the cloud terminal/API layer for your external bot. It is not a trading dashboard. Your bot will call the API to provision, inspect and manage isolated MT5 terminal sessions.</p><div class="notice">No MT5 login password is saved by the current build. Terminal creation stays disabled until secure credential handling and a working MT5 runtime are implemented.</div></div></div></section>
<section class="page" id="terminals"><div class="notice">Terminal provisioning API is defined, but actual terminal creation is not enabled yet. We must first validate MT5 installation, isolated Wine prefixes, process supervision and persistent terminal data.</div><div class="section grid"><div class="card"><div class="muted small">PROVISIONING</div><div class="metric">API</div><div class="muted small">POST /v1/terminals</div></div><div class="card"><div class="muted small">SESSION ISOLATION</div><div class="metric">Per account</div><div class="muted small">Separate terminal data directories</div></div><div class="card"><div class="muted small">LIFECYCLE</div><div class="metric">Managed</div><div class="muted small">Create · status · restart · stop</div></div></div><div class="section card"><h2>Terminal lifecycle endpoints</h2><div class="api"><b class="method">POST</b><span class="code">/v1/terminals</span><p class="muted small">Request terminal provisioning for a broker account.</p></div><div class="api"><b class="method">GET</b><span class="code">/v1/terminals</span><p class="muted small">List terminal instances owned by the API key.</p></div><div class="api"><b class="method">GET</b><span class="code">/v1/terminals/{terminal_id}</span><p class="muted small">Read terminal and account connection status.</p></div><div class="api"><b class="method">POST</b><span class="code">/v1/terminals/{terminal_id}/restart</span></div><div class="api"><b class="method">DELETE</b><span class="code">/v1/terminals/{terminal_id}</span></div></div></section>
<section class="page" id="api"><div class="card"><h2>Bot API contract</h2><p class="muted small">Base URL: https://madara-mt5-cloud-production.up.railway.app</p><div class="notice">Send the API key in the Authorization header: Bearer YOUR_API_KEY. Set MADARA_API_KEY in Railway before exposing the API to your bot. Never place the key in public GitHub code.</div><div class="api"><b class="method">GET</b><span class="code">/health</span><span class="pill">PUBLIC</span></div><div class="api"><b class="method">GET</b><span class="code">/diagnostics</span><span class="pill">PUBLIC</span></div><div class="api"><b class="method">POST</b><span class="code">/v1/terminals</span><span class="pill">AUTH REQUIRED</span></div><div class="api"><b class="method">GET</b><span class="code">/v1/terminals</span><span class="pill">AUTH REQUIRED</span></div><div class="api"><b class="method">GET</b><span class="code">/v1/terminals/{id}</span><span class="pill">AUTH REQUIRED</span></div><div class="api"><b class="method">POST</b><span class="code">/v1/terminals/{id}/restart</span><span class="pill">AUTH REQUIRED</span></div><div class="api"><b class="method">DELETE</b><span class="code">/v1/terminals/{id}</span><span class="pill">AUTH REQUIRED</span></div><div class="api"><b class="method">POST</b><span class="code">/v1/keys</span><span class="pill">MASTER KEY</span><p class="muted small">Generate a dedicated bot API key.</p></div><div class="api"><b class="method">GET</b><span class="code">/v1/keys</span><span class="pill">MASTER KEY</span></div><div class="api"><b class="method">POST</b><span class="code">/v1/keys/{id}/revoke</span><span class="pill">MASTER KEY</span></div><div class="api"><b class="method">POST / GET</b><span class="code">/v1/accounts</span><span class="pill">AUTH REQUIRED</span><p class="muted small">Save encrypted account credentials or list accounts owned by this API key.</p></div><div class="api"><b class="method">GET</b><span class="code">/v1/accounts/{id}/credential-status</span><span class="pill">AUTH REQUIRED</span></div><div class="api"><b class="method">DELETE</b><span class="code">/v1/accounts/{id}</span><span class="pill">AUTH REQUIRED</span></div><h3>Provision request example</h3><pre class="log">POST /v1/terminals
Authorization: Bearer YOUR_API_KEY
Content-Type: application/json

{
  "broker": "Broker name",
  "server": "Broker-MT5",
  "login": "12345678",
  "password": "provided securely by bot",
  "account_type": "demo"
}</pre><div class="notice">The request contract is documented only. The current service returns MT5_ENGINE_UNAVAILABLE and does not save the password or pretend a terminal was created.</div></div></section>
<section class="page" id="logs"><div class="card"><div class="head"><h2>Runtime diagnostics</h2><button class="btn" onclick="refresh()">Refresh</button></div><div id="diag" class="log">Checking runtime...</div></div></section>
<section class="page" id="settings"><div class="card"><h2>Service configuration</h2><div class="row"><span class="muted">Hosting</span><span>Railway</span></div><div class="row"><span class="muted">Persistent path</span><span>/data</span></div><div class="row"><span class="muted">API authentication</span><span>Bearer API key</span></div><div class="row"><span class="muted">Terminal runtime</span><span style="color:var(--a)">Pending</span></div><div class="row"><span class="muted">Trading UI</span><span>Not included</span></div><div class="row"><span class="muted">Credential policy</span><span>Never log passwords</span></div></div></section>
</main><script>
const names={overview:'Overview',terminals:'Terminal Manager',api:'API Reference',logs:'Diagnostics',settings:'Configuration'};
function page(id){document.querySelectorAll('.page').forEach(x=>x.classList.toggle('active',x.id===id));document.querySelectorAll('.nav button').forEach(x=>x.classList.toggle('active',x.dataset.page===id));document.getElementById('title').textContent=names[id];document.getElementById('crumb').textContent=id.toUpperCase();history.replaceState(null,'','#'+id)}
document.querySelectorAll('.nav button').forEach(b=>b.onclick=()=>page(b.dataset.page));
async function refresh(){try{const r=await fetch('/diagnostics');const d=await r.json();document.getElementById('db').textContent=d.database.persistent_path?'Mounted':'Not persistent';document.getElementById('wine').textContent=d.wine.available?d.wine.version:'Not installed';document.getElementById('xvfb').textContent=d.xvfb.available?'Available':'Not installed';document.getElementById('diag').textContent=JSON.stringify(d,null,2)}catch(e){document.getElementById('diag').textContent=e.message}}
if(location.hash&&names[location.hash.slice(1)])page(location.hash.slice(1));refresh();
</script></body></html>"""

def api_key_ok():
    expected = os.environ.get("MADARA_API_KEY", "")
    supplied = request.headers.get("Authorization", "")
    if not expected or not supplied.startswith("Bearer "):
        return False
    return hmac.compare_digest(supplied[7:].strip(), expected)


@app.get("/")
def index():
    return render_template_string(HTML)

@app.get("/health")
def health():
    return jsonify({"status":"ok","service":"madara-mt5-cloud","dashboard":"online","terminal_engine":read_probe().get("status", "pending")})

@app.get("/diagnostics")
def diagnostics():
    mem={}
    try:
        for line in open("/proc/meminfo",encoding="utf-8"):
            if line.startswith(("MemTotal:","MemAvailable:")):
                k,v=line.split(":",1); mem[k]=v.strip()
    except Exception: pass
    wine=shutil.which("wine") or shutil.which("wine64")
    try:
        ver=subprocess.run([wine,"--version"],capture_output=True,text=True,timeout=5).stdout.strip() if wine else None
    except Exception as e: ver=str(e)
    return jsonify({"service":"MADARA MT5 CLOUD","stage":"api-terminal-foundation","platform":platform.system(),"architecture":platform.machine(),"memory":mem,"wine":{"available":bool(wine),"path":wine,"version":ver},"xvfb":{"available":bool(shutil.which("Xvfb")),"path":shutil.which("Xvfb")},"terminal":{"ready":read_probe().get("status") == "passed","engine":"wine_mt5_probe","probe":read_probe()},"database":{"path":"/data","persistent_path":os.path.isdir("/data") and os.access("/data",os.W_OK)}})

@app.get("/v1/engine/probe")
def engine_probe():
    return jsonify(read_probe())

@app.route("/v1/terminals",methods=["GET","POST"])
def terminals():
    if request.method=="POST":
        data=request.get_json(silent=True) or {}
        required=("broker","server","login","password","account_type")
        missing=[k for k in required if not str(data.get(k,"")).strip()]
        if missing:
            return jsonify({"error":"Missing required fields","fields":missing}),400
    return jsonify({"error":"MT5 terminal engine is not installed and validated. No terminal was created and no credentials were stored.","code":"MT5_ENGINE_UNAVAILABLE","ready":False}),503

@app.route("/v1/terminals/<terminal_id>",methods=["GET","DELETE"])
@app.post("/v1/terminals/<terminal_id>/restart")
def terminal_lifecycle(terminal_id):
    return jsonify({"error":"MT5 terminal engine is not installed and validated.","code":"MT5_ENGINE_UNAVAILABLE","terminal_id":terminal_id}),503

MANAGEMENT_HTML = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="theme-color" content="#080d0b"><title>MADARA CLOUD MANAGEMENT</title>
<style>
*{box-sizing:border-box}body{margin:0;background:#080d0b;color:#eaf4ed;font:14px system-ui}main{max-width:980px;margin:auto;padding:22px}.top,.head,.item{display:flex;justify-content:space-between;align-items:center;gap:12px}.brand{font-weight:900;letter-spacing:2px;color:#49e58c}.muted{color:#91a69a}.card{background:#101a14;border:1px solid #203329;border-radius:13px;padding:17px;margin:14px 0}.grid{display:grid;grid-template-columns:1fr 1fr;gap:14px}input,select{width:100%;padding:12px;margin:6px 0 12px;border-radius:8px;border:1px solid #294435;background:#080f0b;color:#eaf4ed}button{padding:10px 14px;border:1px solid #28533a;border-radius:8px;background:#153121;color:#49e58c;cursor:pointer}button.danger{color:#ff8792;border-color:#69404a;background:#241318}.item{padding:12px 0;border-bottom:1px solid #203329;flex-wrap:wrap}.item:last-child{border:0}.tag{font-size:11px;color:#e8b65b}.hidden{display:none}.notice{padding:12px;border:1px solid #59451e;background:#211b0d;color:#ddc27c;border-radius:9px;line-height:1.5}.key{overflow-wrap:anywhere;color:#b9f4ce;font-family:monospace}.small{font-size:12px}@media(max-width:650px){main{padding:14px}.grid{grid-template-columns:1fr}.top{align-items:flex-start;flex-direction:column}}
</style></head><body><main>
<div class="top"><div><div class="brand">MADARA MT5 CLOUD</div><h1>Account & API Management</h1><div class="muted small">Control plane for MADARA GOLD</div></div><a href="/" style="color:#49e58c">Overview</a></div>
<section class="card" id="login"><h2>Admin authentication</h2><p class="muted small">Enter the existing MADARA master API key. It stays in this page's memory only and is not saved in browser storage.</p><input id="master" type="password" autocomplete="off" placeholder="MADARA master API key"><button onclick="connect()">Connect</button><div id="loginmsg" class="muted small"></div></section>
<div id="app" class="hidden">
<div class="notice">Terminal engine is still pending. This console can manage API keys and account records, but it does not connect to MT5 or store broker passwords yet. Do not enter broker passwords here.</div>
<div class="grid">
<section class="card"><div class="head"><h2>Create API key</h2></div><input id="keylabel" placeholder="Key name (e.g. MADARA GOLD BOT)"><button onclick="createKey()">Generate API key</button><div id="newkey"></div><div id="keys" class="small"></div></section>
<section class="card"><h2>Add MT5 account record</h2><input id="label" placeholder="Account label"><input id="broker" placeholder="Broker"><input id="server" placeholder="MT5 server"><input id="loginid" placeholder="MT5 login number"><input id="accountpassword" type="password" autocomplete="new-password" placeholder="MT5 account password"><select id="type"><option value="demo">DEMO</option><option value="live">LIVE</option></select><select id="accountkey"><option value="">Owned by admin only</option></select><button onclick="addAccount()">Save account record</button><div class="muted small">Password is encrypted before storage. Terminal connection is still pending.</div></section>
</div>
<section class="card"><div class="head"><h2>Managed accounts</h2><button onclick="loadAccounts()">Refresh</button></div><div id="accounts" class="muted small">No accounts loaded.</div></section>
<div class="card"><button class="danger" onclick="disconnect()">Disconnect admin session</button></div>
</div></main>
<script>
let token='';
async function api(path,method='GET',body){const r=await fetch(path,{method,headers:{'Authorization':'Bearer '+token,'Content-Type':'application/json'},body:body?JSON.stringify(body):undefined});const d=await r.json();if(!r.ok)throw Error(d.error||d.code||('HTTP '+r.status));return d}
async function connect(){token=document.getElementById('master').value.trim();try{await api('/v1/keys');document.getElementById('login').classList.add('hidden');document.getElementById('app').classList.remove('hidden');await loadKeys();await loadAccounts()}catch(e){token='';document.getElementById('loginmsg').textContent='Authentication failed: '+e.message}}
function disconnect(){token='';document.getElementById('master').value='';document.getElementById('app').classList.add('hidden');document.getElementById('login').classList.remove('hidden')}
async function createKey(){try{const d=await api('/v1/keys','POST',{label:document.getElementById('keylabel').value});document.getElementById('newkey').innerHTML='<p class="tag">COPY NOW — shown once</p><div class="key"></div><button onclick="copyNew()">Copy key</button>';document.querySelector('#newkey .key').textContent=d.api_key;window.newApiKey=d.api_key;await loadKeys()}catch(e){alert(e.message)}}
function copyNew(){if(window.newApiKey)navigator.clipboard.writeText(window.newApiKey)}
async function loadKeys(){const d=await api('/v1/keys');document.getElementById('accountkey').innerHTML='<option value="">Owned by admin only</option>'+d.keys.filter(k=>!k.revoked_at).map(k=>'<option value="'+k.id+'">'+k.label+' · '+k.prefix+'</option>').join('');document.getElementById('keys').innerHTML='<h3>API keys</h3>'+d.keys.map(k=>'<div class="item"><div><b></b><div class="muted small"></div><div class="tag"></div></div>'+(k.revoked_at?'<span class="tag">REVOKED</span>':'<button class="danger" data-id="'+k.id+'">Revoke</button>')+'</div>').join('');[...document.querySelectorAll('#keys .item')].forEach((el,i)=>{const k=d.keys[i];el.querySelector('b').textContent=k.label;el.querySelector('.muted').textContent='Prefix: '+k.prefix;el.querySelector('.tag').textContent=k.revoked_at?'Revoked':'Active';const b=el.querySelector('button');if(b)b.onclick=()=>revoke(k.id)})}
async function revoke(id){if(!confirm('Revoke this API key?'))return;try{await api('/v1/keys/'+id+'/revoke','POST',{});await loadKeys()}catch(e){alert(e.message)}}
async function addAccount(){const body={label:document.getElementById('label').value,broker:document.getElementById('broker').value,server:document.getElementById('server').value,login:document.getElementById('loginid').value,password:document.getElementById('accountpassword').value,account_type:document.getElementById('type').value,api_key_id:document.getElementById('accountkey').value};try{await api('/v1/accounts','POST',body);document.getElementById('accountpassword').value='';await loadAccounts()}catch(e){alert(e.message)}}
async function loadAccounts(){try{const d=await api('/v1/accounts');document.getElementById('accounts').innerHTML=d.accounts.length?d.accounts.map(a=>'<div class="item"><div><b></b><div class="muted small"></div><div class="tag"></div></div><button class="danger">Delete</button></div>').join(''):'No account records yet.';[...document.querySelectorAll('#accounts .item')].forEach((el,i)=>{const a=d.accounts[i];el.querySelector('b').textContent=a.label+' · '+a.login;el.querySelector('.muted').textContent=a.broker+' / '+a.server;el.querySelector('.tag').textContent=a.account_type.toUpperCase()+' · '+a.status+' · '+(a.credentials_saved?'ENCRYPTED':'NO CREDENTIAL');el.querySelector('button').onclick=async()=>{if(confirm('Delete account record?')){await api('/v1/accounts/'+a.id,'DELETE');loadAccounts()}}})}catch(e){document.getElementById('accounts').textContent=e.message}}
</script></body></html>"""

from control_plane import register_control_plane
register_control_plane(app, api_key_ok)

@app.get("/management")
def management():
    return render_template_string(MANAGEMENT_HTML)

if __name__=="__main__":
    if len(os.sys.argv) > 1 and os.sys.argv[1] == "--probe":
        run_engine_probe(force=os.environ.get("MADARA_FORCE_PROBE") == "1")
    else:
        app.run(host="0.0.0.0",port=int(os.environ.get("PORT","8080")))
