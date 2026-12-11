"""KaliVibe Studio model planner and supported local maintenance tools."""
import json
import re
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, build_opener, HTTPRedirectHandler, ProxyHandler

OPENAI_ENDPOINT = "https://api.openai.com/v1"
OPENAI_MODEL = "gpt-4.1-mini"
OLLAMA_ENDPOINT = "http://127.0.0.1:11434"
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


def plan(profile, message):
    """Convert one user request into a bounded local task or a chat response."""
    if not profile:
        raise ValueError("Choose a saved chatbot profile.")
    url, model, key, kind = profile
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

