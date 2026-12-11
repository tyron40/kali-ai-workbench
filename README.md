# KaliVibe Studio

A redesigned local AI workspace for Kali Linux, inspired by [AimanMadan/KaliVibe](https://github.com/AimanMadan/KaliVibe) (upstream checkout `69bbd269f86c499955f58918e60790ec5826350d`). Studio uses the existing Workbench's local diagnostics and provider backend, not the upstream unrestricted shell agent. Its assistant runs supported real maintenance actions and shows command results. Neither API keys nor a chatbot account are needed for built-in offline checks.

## Start Studio on your Kali VM

```bash
git clone --recurse-submodules --branch kalivibe-gui https://github.com/tyron40/kali-ai-workbench.git kalivibe-studio
cd kalivibe-studio
./start.sh
```

Open `http://127.0.0.1:8765/` inside the VM if the dedicated desktop window does not launch. Run as a normal user. Configure OpenAI, Ollama or a compatible provider from **AI providers** to use model-backed requests. The server is local-only; the Studio interface uses the existing bounded action runner. Install actions require confirmation. The original KaliVibe repository is pinned as a Git submodule under `upstream/KaliVibe`, preserving its MIT license and CLI exactly as published. Studio uses the separate local Workbench runner rather than exposing arbitrary shell commands through the dashboard.

# Underlying Workbench documentation

A local dashboard for a Kali VMware guest. It combines a chatbot, maintenance results, a live screen panel, consent-based PC pairing, and an activity log.

## Run inside the Kali VM

Run this in Kali with your normal user account once this GitHub repository is public.

```bash
git clone --recurse-submodules --branch kalivibe-gui https://github.com/tyron40/kali-ai-workbench.git kalivibe-studio && cd kalivibe-studio && ./start.sh
```

The launcher creates a local Python environment, installs the dependency on first run, and opens the GUI in a dedicated Chromium app window on the Kali desktop. Public downloads require no GitHub login. For a private repository, GitHub access is required.

Install the desktop prerequisites with `sudo apt install git python3-venv chromium` if they are missing. Run the launcher as your regular Kali user from a terminal inside the graphical desktop. Use `./start.sh --open-browser` to launch it in your default browser. For future launches, run `cd ~/kalivibe-studio && ./start.sh`. To update an existing download, run `git pull --ff-only` from inside the project folder.

Keep the terminal open while using the desktop window. Press Ctrl+C in that terminal to stop the backend. The dashboard opens directly at `http://127.0.0.1:8765/` without a sign-in. The dashboard port grants local access to the Workbench, so keep it on loopback and use only the separate screen-sharing port for sharing PCs. Restarting the server clears device pairings, pending approvals, and task output. Profiles and audit entries survive restarts.

## Save another chatbot API

1. Open **Provider settings**.
2. Choose **OpenAI (API key only)** and paste your API key. Leave the model blank to use GPT-4.1 mini. For a custom OpenAI-compatible provider, enter its base URL and any required API key. Leave the model blank to use the first model listed by its API, or enter a chat model ID if its list is unavailable or starts with a non-chat model.
3. Save the profile to select it in **Assistant**. You can edit multiple profiles, switch between them, or delete them.
4. Try “Show me the available disk space on this machine.”

Hosted profiles use OpenAI-compatible Chat Completions. Native endpoints with a different request format require a compatible gateway. Hosted endpoints use HTTPS. Each request sends the current message and task instructions to the selected provider. The server processes each turn independently.

API keys are encrypted at rest with Fernet and kept out of frontend responses. The database and vault key are stored together in a private state directory, by default `~/.local/share/kali-workbench`. Back up both if you need to migrate profiles. Anyone who obtains the database and its key can decrypt the saved secrets.

## Run a local model offline

1. Install [Ollama](https://ollama.com/download) on Kali or your Windows host. While online, download a model with `ollama pull qwen2.5:1.5b`, or use a model you already have.
2. Disable Ollama cloud features on the machine running Ollama. Set `OLLAMA_NO_CLOUD=1` for its service or set `"disable_ollama_cloud": true` in its `~/.ollama/server.json`, then restart Ollama. See the [Ollama local FAQ](https://docs.ollama.com/faq#how-do-i-disable-ollamas-cloud-features).
3. In **Provider settings**, choose **Local Ollama**. With Ollama running in Kali, leave the address blank to use `http://127.0.0.1:11434`. Click **Find installed models**, optionally choose a model, and save the profile. A blank model uses the first installed model in alphabetical order.
4. Select the profile in **Assistant**. Try “Check disk space and show me the result.” After the software and model are downloaded, this works without internet access or an API key.

If Ollama is running on the Windows VMware host, keep it bound to its default loopback address. From Windows, run the following SSH reverse forward to the Kali guest and keep it open. The Workbench still uses `http://127.0.0.1:11434` from inside Kali. The model runs on Windows and the selected maintenance action runs inside Kali.

```sh
ssh -N -R 127.0.0.1:11434:127.0.0.1:11434 kali@KALI_VM_IP
```

Local model inference can be slow on a CPU. Use a smaller model if startup or responses exceed the three-minute request timeout. Package installs still need the necessary packages available from APT or its cache.

## Tasks

| Ask for | Result |
| --- | --- |
| system info | OS and kernel details |
| disk space | Filesystem capacity |
| memory | RAM and swap |
| failed services | Failed systemd units |
| system warnings | Recent warnings visible to your Linux user |
| storage devices | Local block devices and mount points |
| network interfaces | Local interface names and addresses |
| uptime | Time since boot and load averages |
| package health | Local dpkg package consistency audit |
| package jq | Installed and candidate package versions |
| install jq | Confirmation for an allowlisted package install |

Offline mode uses the phrases above directly. A saved provider can interpret natural language and select a supported action. Actions run as structured argument lists inside the Kali guest. The Results panel shows the exit status and command output and can download that output as text. Read-only processes can be stopped. Installs require a separate confirmation and existing non-interactive authorization for the specific package operation. If sudo denies authorization, the result shows the error. The app itself runs as your normal user.

### Multi-step reports

- **Health check** runs OS, uptime, disk, memory, failed-services, and package-health checks.
- **Storage report** shows filesystem capacity and local block devices.
- **Service report** shows failed services and recent warnings visible to the current Linux user.

The Results panel identifies the machine running the commands and shows each completed step as it runs. Local SQLite storage keeps the 20 latest task results, including any diagnostic data printed in the output. Open them from **Saved results** after a restart.

The Workbench uses its own implementation. [TelescaAntonio/kali-ai](https://github.com/TelescaAntonio/kali-ai) and [Yeriahz/ai-security-lab](https://github.com/Yeriahz/ai-security-lab) were design references for a guest-local control interface and VM isolation.

## Share a connected PC screen

The Workbench server listens only on loopback. Enable an authenticated SSH service on the Kali VM and use a network where the PC can reach that service, such as VMware host-only networking. On the sharing PC, open PowerShell or Terminal and keep this connection running, replacing the username and VM address.

```sh
ssh -N -L 127.0.0.1:8766:127.0.0.1:8766 kali@KALI_VM_IP
```

1. In the dashboard, enter the PC name and click **Create pairing link**.
2. On the sharing PC, open the generated URL in a desktop browser with screen-sharing support.
3. Click **Choose screen** and approve the desired window, tab, or display in the browser.
4. In the dashboard, click **View**. Either side can end the screen session. The PC can click **Stop sharing** and the operator can click **Revoke**.

The live panel is view-only and refreshes periodically. It keeps only the latest frame in memory and does not record video. Stop sharing before passing a device to another user. Pairing links are bearer credentials and remain usable until revoked or the server restarts.

For interactive keyboard and mouse control, enter an optional URL to an already configured, authenticated remote desktop client such as noVNC. **Control** opens it in a separate tab. Authorization and termination for that remote session are handled by the remote desktop service. Revoking the Workbench pairing ends the Workbench screen feed. The connected PC shares its screen only after someone chooses a capture source.

## Project layout

- `server.py` serves the dashboard, provider profiles, audited task runner, and screen pairing API.
- `web/` contains the dashboard, screen-share consent page, and browser code.
- `requirements.txt` contains the vault dependency.
- `test_workbench.py` exercises the HTTP API with a fake chatbot and disposable state directory.

Run the verification suite from the project root with `.venv/bin/python -m unittest -v`. To change the operator port or state directory, set `WORKBENCH_PORT`, `WORKBENCH_SHARE_PORT`, or `WORKBENCH_STATE` before startup. The Workbench is designed as a single-operator local application.
