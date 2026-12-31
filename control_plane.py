import os, sqlite3, hashlib, secrets, time
from flask import request, jsonify
from cryptography.fernet import Fernet, InvalidToken

DB_PATH = os.environ.get("MADARA_DB_PATH", "/data/madara_control.db")
if not os.path.isdir(os.path.dirname(DB_PATH)):
    DB_PATH = "/tmp/madara_control.db"

def db():
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    return conn

def credential_cipher():
    key = os.environ.get("MADARA_CREDENTIALS_KEY", "").strip()
    if not key:
        raise RuntimeError("MADARA_CREDENTIALS_KEY is not configured")
    return Fernet(key.encode("ascii"))

def init_db():
    with db() as c:
        c.execute("""CREATE TABLE IF NOT EXISTS api_keys (
            id TEXT PRIMARY KEY, label TEXT NOT NULL, prefix TEXT NOT NULL,
            key_hash TEXT NOT NULL UNIQUE, created_at INTEGER NOT NULL,
            revoked_at INTEGER, last_used_at INTEGER
        )""")
        c.execute("""CREATE TABLE IF NOT EXISTS accounts (
            id TEXT PRIMARY KEY, owner_key_id TEXT NOT NULL, label TEXT NOT NULL,
            broker TEXT NOT NULL, server TEXT NOT NULL, login TEXT NOT NULL,
            account_type TEXT NOT NULL CHECK(account_type IN ('demo','live')),
            status TEXT NOT NULL DEFAULT 'credentials_saved',
            terminal_id TEXT, created_at INTEGER NOT NULL,
            password_enc TEXT
        )""")
        columns = {r["name"] for r in c.execute("PRAGMA table_info(accounts)").fetchall()}
        if "password_enc" not in columns:
            c.execute("ALTER TABLE accounts ADD COLUMN password_enc TEXT")
        c.execute("CREATE INDEX IF NOT EXISTS idx_accounts_owner ON accounts(owner_key_id)")

def hash_key(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()

def resolve_key(raw):
    if not raw:
        return None
    with db() as c:
        row = c.execute("SELECT id,label FROM api_keys WHERE key_hash=? AND revoked_at IS NULL", (hash_key(raw),)).fetchone()
        if row:
            c.execute("UPDATE api_keys SET last_used_at=? WHERE id=?", (int(time.time()), row["id"]))
            return {"id": row["id"], "label": row["label"], "admin": False}
    return None

def register_control_plane(app, master_key_ok):
    init_db()

    @app.before_request
    def authenticate_control_api():
        if request.path.startswith("/v1/") and not master_key_ok():
            token = request.headers.get("Authorization", "")
            raw = token[7:].strip() if token.startswith("Bearer ") else ""
            identity = resolve_key(raw)
            if identity is None:
                return jsonify({"error":"Unauthorized","code":"INVALID_API_KEY"}), 401
            request.madara_identity = identity
        elif request.path.startswith("/v1/"):
            request.madara_identity = {"id":"master","label":"MADARA MASTER","admin":True}

    @app.get("/v1/keys")
    def list_keys():
        if not request.madara_identity.get("admin"):
            return jsonify({"error":"Admin key required"}), 403
        with db() as c:
            rows = c.execute("SELECT id,label,prefix,created_at,revoked_at,last_used_at FROM api_keys ORDER BY created_at DESC").fetchall()
        return jsonify({"keys":[dict(r) for r in rows]})

    @app.post("/v1/keys")
    def create_key():
        if not request.madara_identity.get("admin"):
            return jsonify({"error":"Admin key required"}), 403
        data = request.get_json(silent=True) or {}
        label = str(data.get("label","")).strip()[:80]
        if not label:
            return jsonify({"error":"Key label is required"}), 400
        raw = "mdr_live_" + secrets.token_urlsafe(36)
        key_id = secrets.token_hex(8)
        with db() as c:
            c.execute("INSERT INTO api_keys(id,label,prefix,key_hash,created_at) VALUES(?,?,?,?,?)",
                      (key_id,label,raw[:17],hash_key(raw),int(time.time())))
        return jsonify({"id":key_id,"label":label,"api_key":raw,"warning":"Copy this key now. It cannot be retrieved again."}), 201

    @app.post("/v1/keys/<key_id>/revoke")
    def revoke_key(key_id):
        if not request.madara_identity.get("admin"):
            return jsonify({"error":"Admin key required"}), 403
        with db() as c:
            cur = c.execute("UPDATE api_keys SET revoked_at=? WHERE id=? AND revoked_at IS NULL", (int(time.time()),key_id))
        if not cur.rowcount:
            return jsonify({"error":"Key not found or already revoked"}), 404
        return jsonify({"ok":True,"id":key_id,"revoked":True})

    @app.route("/v1/accounts", methods=["GET","POST"])
    def accounts():
        ident = request.madara_identity
        if request.method == "POST":
            data = request.get_json(silent=True) or {}
            required = ("label","broker","server","login","account_type","password")
            missing = [k for k in required if not str(data.get(k,"")).strip()]
            if missing:
                return jsonify({"error":"Missing required fields","fields":missing}), 400
            if data["account_type"] not in ("demo","live"):
                return jsonify({"error":"account_type must be demo or live"}), 400
            password = str(data["password"])
            if len(password) > 512:
                return jsonify({"error":"Password exceeds the maximum length"}), 400
            try:
                encrypted = credential_cipher().encrypt(password.encode("utf-8")).decode("ascii")
            except Exception:
                return jsonify({"error":"Credential encryption is unavailable. No account data was saved.","code":"CREDENTIAL_ENCRYPTION_UNAVAILABLE"}), 503
            owner = ident["id"]
            if ident.get("admin") and data.get("api_key_id"):
                with db() as c:
                    active = c.execute("SELECT id FROM api_keys WHERE id=? AND revoked_at IS NULL", (str(data["api_key_id"]),)).fetchone()
                if not active:
                    return jsonify({"error":"Selected API key is not active"}), 400
                owner = str(data["api_key_id"])
            account_id = secrets.token_hex(12)
            with db() as c:
                c.execute("""INSERT INTO accounts(id,owner_key_id,label,broker,server,login,account_type,created_at,password_enc,status)
                    VALUES(?,?,?,?,?,?,?,?,?,?)""",
                    (account_id,owner,str(data["label"])[:80],str(data["broker"])[:100],
                     str(data["server"])[:120],str(data["login"])[:80],data["account_type"],
                     int(time.time()),encrypted,"credentials_saved"))
            return jsonify({"id":account_id,"label":str(data["label"])[:80],"broker":str(data["broker"])[:100],
                "server":str(data["server"])[:120],"login":str(data["login"])[:80],
                "account_type":data["account_type"],"status":"credentials_saved",
                "credential_storage":"encrypted","terminal_id":None,
                "note":"Credentials are encrypted at rest. MT5 terminal login is not yet active."}), 201
        with db() as c:
            if ident.get("admin"):
                rows = c.execute("""SELECT id,label,broker,server,login,account_type,status,terminal_id,created_at,owner_key_id,
                    CASE WHEN password_enc IS NULL THEN 0 ELSE 1 END AS credentials_saved
                    FROM accounts ORDER BY created_at DESC""").fetchall()
            else:
                rows = c.execute("""SELECT id,label,broker,server,login,account_type,status,terminal_id,created_at,
                    CASE WHEN password_enc IS NULL THEN 0 ELSE 1 END AS credentials_saved
                    FROM accounts WHERE owner_key_id=? ORDER BY created_at DESC""",(ident["id"],)).fetchall()
        return jsonify({"accounts":[dict(r) for r in rows]})

    @app.get("/v1/accounts/<account_id>/credential-status")
    def credential_status(account_id):
        ident = request.madara_identity
        with db() as c:
            if ident.get("admin"):
                row = c.execute("SELECT id,owner_key_id,password_enc FROM accounts WHERE id=?",(account_id,)).fetchone()
            else:
                row = c.execute("SELECT id,owner_key_id,password_enc FROM accounts WHERE id=? AND owner_key_id=?",(account_id,ident["id"])).fetchone()
        if not row:
            return jsonify({"error":"Account not found"}),404
        return jsonify({"account_id":account_id,"credentials_saved":bool(row["password_enc"]),"encrypted_at_rest":bool(row["password_enc"])})

    @app.delete("/v1/accounts/<account_id>")
    def delete_account(account_id):
        ident = request.madara_identity
        with db() as c:
            if ident.get("admin"):
                cur = c.execute("DELETE FROM accounts WHERE id=?",(account_id,))
            else:
                cur = c.execute("DELETE FROM accounts WHERE id=? AND owner_key_id=?",(account_id,ident["id"]))
        if not cur.rowcount:
            return jsonify({"error":"Account not found"}), 404
        return jsonify({"ok":True,"id":account_id,"deleted":True,"credentials_deleted":True})

    app.register_blueprint(app.blueprints.get("madara_control")) if False else None
    from flask import Blueprint
    bp = Blueprint("madara_control", __name__)
    app.register_blueprint(bp)
