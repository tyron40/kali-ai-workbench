import argparse
import json
import os
import re
import secrets
import shutil
import signal
import socket
import tempfile
import sqlite3
import subprocess
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, build_opener, HTTPRedirectHandler, ProxyHandler

from cryptography.fernet import Fernet

WEB = Path(__file__).resolve().parent / "web"
STATE = Path(os.environ.get("WORKBENCH_STATE", Path.home() / ".local/share/kali-workbench"))
PORT = int(os.environ.get("WORKBENCH_PORT", "8765"))
SHARE_PORT = int(os.environ.get("WORKBENCH_SHARE_PORT", str(PORT + 1)))
ORIGIN = f"http://127.0.0.1:{PORT}"
OPENAI_ENDPOINT = "https://api.openai.com/v1"
OPENAI_MODEL = "gpt-4.1-mini"
OLLAMA_ENDPOINT = "http://127.0.0.1:11434"
STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
KEY = STATE / "vault.key"
try:
    with os.fdopen(os.open(KEY, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as key:
        key.write(Fernet.generate_key())
except FileExistsError:
    pass
VAULT = Fernet(KEY.read_bytes())
LOCK = threading.RLock()
DEVICES = {}
JOBS = {}
APPROVALS = {}
PACKAGE = re.compile(r"[a-z0-9][a-z0-9+.-]{0,79}")
TOOLS = {
    "system": ("uname", "-a"),
    "disk": ("df", "-h"),
    "memory": ("free", "-h"),
    "services": ("systemctl", "--failed", "--no-pager", "--plain"),
    "logs": ("journalctl", "-p", "warning", "-n", "35", "--no-pager"),
    "package": ("apt-cache", "policy"),
    "devices": ("lsblk", "--output", "NAME,SIZE,TYPE,FSTYPE,MOUNTPOINTS"),
    "interfaces": ("ip", "-brief", "address", "show"),
    "uptime": ("uptime",),
    "package-health": ("dpkg", "--audit"),
    "install": ("sudo", "-n", "apt-get", "install", "-y", "--"),
}
WORKFLOWS = {
    "health check": ("system", "uptime", "disk", "memory", "services", "package-health"),
    "storage report": ("disk", "devices"),
    "service report": ("services", "logs"),
}
INSTALLABLE = frozenset({"htop", "tree", "jq", "ripgrep", "tmux", "nano", "vim", "curl", "git"})


def database():
    return sqlite3.connect(STATE / "workbench.db")


with database() as db:
    db.executescript("""
    CREATE TABLE IF NOT EXISTS profiles
      (id TEXT PRIMARY KEY, name TEXT, endpoint TEXT, model TEXT, encrypted_key BLOB);
    CREATE TABLE IF NOT EXISTS reports
      (id TEXT PRIMARY KEY, time INTEGER, action TEXT, status TEXT, output TEXT);
    CREATE TABLE IF NOT EXISTS audit
      (id INTEGER PRIMARY KEY, time INTEGER, action TEXT, detail TEXT);
    """)
    if "kind" not in {column[1] for column in db.execute("PRAGMA table_info(profiles)")}:
        db.execute("ALTER TABLE profiles ADD COLUMN kind TEXT NOT NULL DEFAULT 'compatible'")


def audit(action, detail):
    with database() as db:
        db.execute("INSERT INTO audit(time,action,detail) VALUES (?,?,?)",
                   (int(time.time()), action, detail))


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def endpoint(raw):
    url = urlsplit(raw)
    local = url.hostname in {"127.0.0.1", "::1", "localhost"}
    if (not url.hostname or url.username is not None or url.query or url.fragment
            or (url.scheme != "https" and not (local and url.scheme == "http"))):
        raise ValueError("Enter an HTTPS API base URL or a local HTTP endpoint.")
    return raw.rstrip("/") + "/chat/completions"


def ollama_base(raw):
    url = urlsplit(raw.strip() or OLLAMA_ENDPOINT)
    if (url.scheme != "http" or url.hostname not in {"127.0.0.1", "::1", "localhost"}
            or url.username is not None or url.path not in {"", "/"}
            or url.query or url.fragment):
        raise ValueError("Enter a local Ollama URL such as http://127.0.0.1:11434.")
    host = "[::1]" if url.hostname == "::1" else "127.0.0.1"
    return f"http://{host}:{url.port if url.port is not None else 11434}"


def ollama_models(url):
    opener = build_opener(NoRedirect(), ProxyHandler({}))
    try:
        with opener.open(ollama_base(url) + "/api/tags", timeout=5) as response:
            models = json.loads(response.read(512_000))["models"]
        return sorted({item["name"] for item in models
                       if isinstance(item["name"], str) and not item.get("remote_host")})
    except OSError:
        raise ValueError("Could not reach Ollama. Start it inside the VM or open its SSH tunnel.") from None
    except (ValueError, KeyError, TypeError, AttributeError):
        raise ValueError("Ollama did not return a valid model list.") from None


def compatible_model(url, headers):
    request = Request(url.rstrip("/") + "/models", headers=headers)
    opener = build_opener(NoRedirect(), ProxyHandler({}))
    try:
        with opener.open(request, timeout=10) as response:
            models = json.loads(response.read(512_000))["data"]
        for item in models:
            model = item.get("id")
            if isinstance(model, str) and model:
                return model
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
    raise ValueError("This provider did not list any models. Edit the profile and enter a Model ID.")


def plan(profile_id, message):
    with database() as db:
        row = db.execute("SELECT endpoint,model,encrypted_key,kind FROM profiles WHERE id=?",
                         (profile_id,)).fetchone()
    if not row:
        raise ValueError("Choose a saved chatbot profile.")
    url, model, encrypted, kind = row
    key = VAULT.decrypt(encrypted).decode()
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = "Bearer " + key
    if not model:
        model = compatible_model(url, headers)
    instruction = (
        "You are a single-turn desktop support assistant. Return a JSON object with "
        "reply, action, and package string fields. action must be one of chat, "
        "system, disk, memory, services, logs, package, install, devices (local storage), "
        "interfaces (local network addresses), uptime, package-health (dpkg audit), or one of the read-only "
        "workflows: health check, storage report, service report. Use chat to answer "
        "questions, and choose a tool only for an explicit routine maintenance "
        "request for this Kali machine. package takes a single Debian package name. "
        "For install the supported packages are: " + ", ".join(sorted(INSTALLABLE)) +
        ". Never supply commands, flags, or paths for execution."
    )
    payload = {"model": model, "messages": [
        {"role": "system", "content": instruction},
        {"role": "user", "content": message},
    ]}
    if kind == "ollama":
        payload.update(stream=False, format="json", options={"num_predict": 600})
        target = ollama_base(url) + "/api/chat"
    else:
        target = endpoint(OPENAI_ENDPOINT if kind == "openai" else url)
    request = Request(target, json.dumps(payload).encode(), headers)
    opener = build_opener(NoRedirect(), ProxyHandler({}))
    try:
        with opener.open(request, timeout=180 if kind == "ollama" else 25) as response:
            raw = json.loads(response.read(512_000))
        message = raw["message"] if kind == "ollama" else raw["choices"][0]["message"]
        content = message["content"].strip()
        if content.startswith("```") and content.endswith("```"):
            content = content.split("\n", 1)[1][:-3].strip()
        result = json.loads(content)
        if not isinstance(result, dict) or not isinstance(result.get("reply"), str):
            raise ValueError
        return result
    except HTTPError as exc:
        raise ValueError(f"Chatbot provider returned HTTP {exc.code}.") from None
    except (URLError, OSError):
        raise ValueError("Could not reach the chatbot provider.") from None
    except (ValueError, KeyError, AttributeError, IndexError, TypeError):
        raise ValueError("The chatbot returned an unreadable task plan.") from None


def local_plan(message):
    lower = " ".join(message.lower().split()).rstrip("?.!")
    if lower.startswith("run "):
        lower = lower[4:]
    if lower in WORKFLOWS:
        return {"reply": f"Running the {lower} on this machine.", "action": lower}
    disk_request = (
        r"(?:(?:please |can you |could you )?(?:check|find|show|display)(?: me)? (?:the |my |available |free )?)?"
        r"(?:disk|disc) space(?: usage| available| on (?:this|my) (?:machine|kali|vm))?"
        r"|how much (?:free |available )?(?:disk|disc) space (?:do i have|is (?:left|available))"
    )
    if re.fullmatch(disk_request, lower):
        return {"reply": "Running the disk space check on this machine.", "action": "disk"}
    for action, phrases in {
        "disk": ("disk", "storage", "disk space"),
        "system": ("system", "system info", "kernel"),
        "memory": ("memory", "ram"),
        "services": ("services", "failed services"),
        "logs": ("logs", "system warnings"),
        "devices": ("storage devices", "block devices"),
        "interfaces": ("network interfaces", "local interfaces"),
        "uptime": ("uptime",),
        "package-health": ("package health", "package audit"),
    }.items():
        if lower in phrases:
            return {"reply": f"Checking {action} on this machine.", "action": action}
    words = lower.split()
    if len(words) == 2 and words[0] in {"package", "install"}:
        return {"reply": f"{words[0].capitalize()} request for {words[1]}.",
                "action": words[0], "package": words[1]}
    return None


OFFLINE_HELP = {"reply": "Choose a saved chatbot for natural-language requests. "
                     "Offline commands include disk space, memory, failed services, "
                     "system warnings, storage devices, network interfaces, uptime, package health, "
                     "package jq, and install jq.", "action": "chat"}


def command(action, package):
    if not isinstance(action, str) or action not in TOOLS:
        raise ValueError("This task is outside the supported maintenance actions.")
    if action in {"package", "install"}:
        if not isinstance(package, str) or not PACKAGE.fullmatch(package):
            raise ValueError("Enter a single package name.")
        if action == "install" and package not in INSTALLABLE:
            raise ValueError("That package is outside the supported install list.")
        return (*TOOLS[action], package)
    return TOOLS[action]


def stop(job):
    process = job.get("process")
    if process and process.poll() is None:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


def run_step(job, argv):
    try:
        with tempfile.TemporaryFile() as log:
            with LOCK:
                if job["cancel"]:
                    return "stopped", ""
                process = subprocess.Popen(argv, stdout=log, stderr=log, stdin=subprocess.DEVNULL,
                                           start_new_session=True,
                                           env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin",
                                                "LC_ALL": "C", "DEBIAN_FRONTEND": "noninteractive"})
                job["process"] = process
            try:
                timeout = None if job["action"] == "install" else 120
                status = "complete" if process.wait(timeout=timeout) == 0 else "failed"
            except subprocess.TimeoutExpired:
                stop(job)
                process.wait()
                status = "timed out"
            log.seek(0)
            output = log.read(64_000).decode(errors="replace")
            if log.read(1):
                output += "\n[Output truncated]"
            return status, output
    except OSError:
        return "failed", "This maintenance command is unavailable on this machine."


def execute(job_id, job, argv):
    workflow = WORKFLOWS.get(job["action"])
    steps = [(action, TOOLS[action]) for action in workflow] if workflow else [(job["action"], argv)]
    output = ""
    status = "complete"
    for index, (action, args) in enumerate(steps, 1):
        with LOCK:
            if job["cancel"]:
                break
            job["step"] = f"{index}/{len(steps)} · {action}"
        result, text = run_step(job, args)
        if result != "complete":
            status = result if not workflow else "completed with issues"
        output += f"== {action} [{result}] ==\n{text.rstrip()}\n\n" if workflow else text
        with LOCK:
            job["output"] = output
    with LOCK:
        status = "stopped" if job["cancel"] else status
        with database() as db:
            db.execute("INSERT INTO reports VALUES (?,?,?,?,?)",
                       (job_id, int(time.time()), job["action"], status, output))
            db.execute("DELETE FROM reports WHERE id NOT IN "
                       "(SELECT id FROM reports ORDER BY rowid DESC LIMIT 20)")
        job.update(status=status, output=output, step="")
        audit("task finished", f'{job["action"]} · {status}')


def start(action, argv):
    with LOCK:
        if any(job["status"] == "running" for job in JOBS.values()):
            raise ValueError("A task is already running.")
        if len(JOBS) >= 50:
            del JOBS[next(iter(JOBS))]
        job_id = secrets.token_hex(10)
        job = {"action": action, "status": "running", "output": "", "cancel": False, "step": ""}
        JOBS[job_id] = job
        audit("task started", action)
        threading.Thread(target=execute, args=(job_id, job, argv), daemon=True).start()
        return job_id


def device_state(device):
    if not device["active"]:
        return "revoked"
    return "sharing" if time.time() - device["seen"] < 8 else "waiting"


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        return

    def reply(self, code, data, kind="application/json"):
        if kind == "application/json":
            data = json.dumps(data).encode()
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; img-src 'self' blob:; frame-ancestors 'none'")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def local(self):
        return self.headers.get("Host") == f"127.0.0.1:{PORT}"

    def static(self, page):
        mime = {"html": "text/html", "js": "text/javascript", "css": "text/css"}
        return self.reply(200, (WEB / page).read_bytes(), mime[page.split(".")[-1]])

    def get(self):
        if not self.local():
            return self.reply(403, {"error": "Use the local dashboard."})
        url = urlsplit(self.path)
        page = {"/": "index.html", "/app.js": "app.js", "/style.css": "style.css"}.get(url.path)
        if page:
            return self.static(page)
        if url.path == "/api/state":
            with database() as db:
                profiles = db.execute("SELECT id,name,endpoint,model,kind FROM profiles ORDER BY name").fetchall()
                reports = db.execute("SELECT id,time,action,status FROM reports ORDER BY rowid DESC").fetchall()
                events = db.execute("SELECT time,action,detail FROM audit ORDER BY id DESC LIMIT 30").fetchall()
            with LOCK:
                devices = [{"id": key, "name": d["name"], "status": device_state(d), "desktop": d["desktop"]}
                           for key, d in DEVICES.items()]
            return self.reply(200, {"profiles": profiles, "events": events, "devices": devices,
                                    "reports": reports, "host": socket.gethostname()})
        report = re.fullmatch(r"/api/reports/([0-9a-f]{20})", url.path)
        if report:
            with database() as db:
                row = db.execute("SELECT action,status,output FROM reports WHERE id=?",
                                 (report[1],)).fetchone()
            if row:
                return self.reply(200, dict(zip(("action", "status", "output"), row)))
        match = re.fullmatch(r"/api/(jobs|screen)/([0-9a-f]{20})", url.path)
        if match:
            kind, key = match.groups()
            with LOCK:
                item = (JOBS if kind == "jobs" else DEVICES).get(key)
                if item and kind == "jobs":
                    return self.reply(200, {k: item[k] for k in ("action", "status", "output", "step")})
                if item and device_state(item) == "sharing" and item["frame"]:
                    return self.reply(200, item["frame"], "image/jpeg")
        return self.reply(404, {"error": "Result unavailable."})

    def read_body(self):
        size = int(self.headers.get("Content-Length", "0"))
        if not 0 <= size <= 850_000:
            raise ValueError("Request too large.")
        return self.rfile.read(size)

    def post(self):
        if not self.local() or self.headers.get("Origin") != ORIGIN:
            return self.reply(403, {"error": "Use the local dashboard."})
        body = json.loads(self.read_body())
        if not isinstance(body, dict):
            raise ValueError("Invalid request.")
        return self.reply(200, self.action(urlsplit(self.path).path, body))

    def upload(self, raw):
        auth = self.headers.get("Authorization", "")
        key, _, token = auth.removeprefix("Bearer ").partition(".")
        with LOCK:
            d = DEVICES.get(key)
            if not d or not d["active"] or not secrets.compare_digest(d["token"], token):
                return self.reply(403, {"error": "Pairing is unavailable."})
            if raw and not (raw.startswith(b"\xff\xd8") and raw.endswith(b"\xff\xd9")):
                raise ValueError("Invalid screen frame.")
            d.update(frame=raw, seen=time.time() if raw else 0)
        return self.reply(200, {})

    def action(self, path, body):
        key = str(body.get("id", ""))
        if path == "/api/ollama-models":
            return {"models": ollama_models(str(body.get("endpoint", "")))}
        if path == "/api/profile":
            name, url, model, secret = (str(body.get(k, "")).strip()
                                        for k in ("name", "endpoint", "model", "key"))
            kind = body.get("kind") or ("compatible" if url else "openai")
            if kind == "openai":
                name, url, model = name or "OpenAI", OPENAI_ENDPOINT, model or OPENAI_MODEL
            if not name or max(len(name), len(model)) > 120:
                raise ValueError("Enter a profile name and use at most 120 characters for the name and model.")
            if kind == "ollama":
                url = ollama_base(url)
                models = ollama_models(url)
                if not models or (model and model not in models):
                    raise ValueError("Download or choose a model already installed in Ollama.")
                model = model or models[0]
            elif kind in {"compatible", "openai"}:
                endpoint(url)
            else:
                raise ValueError("Choose a supported provider type.")
            with database() as db:
                existing = db.execute("SELECT encrypted_key,kind,endpoint FROM profiles WHERE id=?", (key,)).fetchone()
                if kind == "ollama":
                    secret = ""
                keep_key = existing and kind != "ollama" and existing[1:] == (kind, url) and not secret
                if kind == "openai" and not (secret or keep_key):
                    raise ValueError("Enter an OpenAI API key.")
                if (kind == "compatible" and existing and existing[1:] != (kind, url)
                        and not secret and VAULT.decrypt(existing[0])):
                    raise ValueError("Enter an API key for the changed provider or create a new profile.")
                encrypted = existing[0] if keep_key else VAULT.encrypt(secret.encode())
                profile_id = key if existing else secrets.token_hex(10)
                db.execute("INSERT OR REPLACE INTO profiles VALUES (?,?,?,?,?,?)",
                           (profile_id, name, url, model, encrypted, kind))
            return {"id": profile_id}
        if path == "/api/delete-profile":
            with database() as db:
                db.execute("DELETE FROM profiles WHERE id=?", (key,))
            return {}
        if path == "/api/chat":
            message = str(body.get("message", "")).strip()
            if not 1 <= len(message) <= 4000:
                raise ValueError("Enter a message under 4,001 characters.")
            result = local_plan(message)
            if not result and message.lower().rstrip("?.!") in {"do it", "do it for me", "run it", "run it again"}:
                prior = str(body.get("previous", ""))[:4000]
                previous_task = local_plan(prior)
                if previous_task and previous_task["action"] != "install":
                    result = previous_task
            if not result:
                result = plan(key, message) if key else OFFLINE_HELP
            action = result.get("action", "chat")
            reply = {"reply": result["reply"][:5000]}
            if action == "chat":
                return reply
            if isinstance(action, str) and action in WORKFLOWS:
                return {**reply, "job": start(action, None)}
            argv = command(action, result.get("package"))
            if action == "install":
                with LOCK:
                    now = time.monotonic()
                    for expired in [k for k, value in APPROVALS.items() if value[0] < now]:
                        del APPROVALS[expired]
                    token = secrets.token_urlsafe(24)
                    APPROVALS[token] = (now + 180, argv)
                return {**reply, "approval": token, "package": argv[-1]}
            return {**reply, "job": start(action, argv)}
        if path == "/api/approve":
            with LOCK:
                expiry, argv = APPROVALS.get(key, (0, ()))
                if expiry < time.monotonic():
                    raise ValueError("This approval expired. Request the install again.")
                job = start("install", argv)
                del APPROVALS[key]
                return {"job": job}
        if path == "/api/stop":
            with LOCK:
                job = JOBS.get(key)
                if job and job["status"] == "running" and job["action"] != "install":
                    job["cancel"] = True
                    stop(job)
            return {}
        if path == "/api/pair":
            name = str(body.get("name", "")).strip()[:80]
            desktop = str(body.get("desktop", "")).strip()
            if desktop:
                url = urlsplit(desktop)
                local = url.hostname in {"127.0.0.1", "localhost", "::1"}
                if (not url.hostname or url.username is not None
                        or (url.scheme != "https" and not (local and url.scheme == "http"))):
                    raise ValueError("Use an HTTPS remote desktop URL or local HTTP.")
            if not name:
                raise ValueError("Enter a device name.")
            with LOCK:
                if len(DEVICES) >= 20:
                    raise ValueError("Remove a device before adding another.")
                key, token = secrets.token_hex(10), secrets.token_urlsafe(32)
                DEVICES[key] = {"name": name, "desktop": desktop, "active": True, "token": token, "seen": 0, "frame": b""}
            audit("pairing created", name)
            return {"id": key, "url": f"http://127.0.0.1:{SHARE_PORT}/share#code={key}.{token}"}
        if path == "/api/revoke":
            with LOCK:
                d = DEVICES.pop(key, None)
                if d:
                    audit("pairing revoked", d["name"])
            return {}
        raise ValueError("Unknown request.")

    def do_GET(self):
        self.get()

    def do_POST(self):
        try:
            self.post()
        except (ValueError, KeyError) as exc:
            self.reply(400, {"error": str(exc)})


class ShareHandler(Handler):
    def local(self):
        return self.headers.get("Host") == f"127.0.0.1:{SHARE_PORT}"

    def get(self):
        page = {"/share": "share.html", "/share.js": "share.js",
                "/style.css": "style.css"}.get(urlsplit(self.path).path)
        if not self.local() or not page:
            return self.reply(404, {"error": "Screen sharing page unavailable."})
        return self.static(page)

    def post(self):
        if not self.local() or urlsplit(self.path).path != "/api/share":
            return self.reply(404, {"error": "Screen sharing endpoint unavailable."})
        return self.upload(self.read_body())


def open_desktop(url):
    chromium = shutil.which("chromium") or shutil.which("google-chrome")
    if not chromium:
        print("Install chromium for the desktop window or run ./start.sh --open-browser.", flush=True)
        return
    if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        print("Open the printed URL from a browser in the Kali desktop session.", flush=True)
        return
    try:
        # Separate the app window and its local sign-in from regular browsing.
        subprocess.Popen([chromium, f"--app={url}",
                          f"--user-data-dir={STATE.resolve() / 'desktop-browser'}"],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        print("Could not open the desktop window. Open the printed URL manually.", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Run Kali AI Workbench.")
    launch = parser.add_mutually_exclusive_group()
    launch.add_argument("--desktop", action="store_true", help="Open a dedicated app window in Kali.")
    launch.add_argument("--open-browser", action="store_true", help="Open the default browser.")
    args = parser.parse_args()
    with (ThreadingHTTPServer(("127.0.0.1", PORT), Handler) as server,
          ThreadingHTTPServer(("127.0.0.1", SHARE_PORT), ShareHandler) as sharing):
        threading.Thread(target=sharing.serve_forever, daemon=True).start()
        dashboard_url = ORIGIN + "/"
        print(f"Dashboard  {dashboard_url}", flush=True)
        if args.desktop:
            open_desktop(dashboard_url)
        elif args.open_browser:
            threading.Thread(target=webbrowser.open, args=(dashboard_url,), daemon=True).start()
        server.serve_forever()
