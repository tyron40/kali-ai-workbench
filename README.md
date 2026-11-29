# Kali AI Workbench

A local dashboard for a Kali VMware guest. It combines a chatbot, maintenance results, a live screen panel, consent-based PC pairing, and an activity log.

## Run inside the Kali VM

Use your normal Kali user account.

```bash
sudo apt update
sudo apt install python3-venv
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python server.py
```

Open the dashboard URL printed in the terminal. If your browser is on the Windows host, forward port 8765 with the SSH command below and open the same URL there. Keep the startup URL private. Restarting the server issues a new session and clears device pairings, pending approvals, and task output. Profiles and audit entries survive restarts.

## Save another chatbot API

1. Open **Provider settings**.
2. Enter a name, API base URL, provider model ID, and API key if required. The server appends `/chat/completions` to the base URL.
3. Save the profile and select it in **Assistant**. You can edit multiple profiles, switch between them, or delete them.
4. Try “Show me the available disk space on this machine.”

The API must implement OpenAI-compatible Chat Completions. Native endpoints with a different request format require a compatible gateway. Hosted endpoints use HTTPS. Local endpoints can use HTTP on loopback. For example, use `http://127.0.0.1:11434/v1` for an Ollama server already running inside the Kali guest with the configured model installed. Each request sends the current message and task instructions to the selected provider. The server processes each turn independently.

API keys are encrypted at rest with Fernet and kept out of frontend responses. The database and vault key are stored together in a private state directory, by default `~/.local/share/kali-workbench`. Back up both if you need to migrate profiles. Anyone who obtains the database and its key can decrypt the saved secrets.

## Tasks

| Ask for | Result |
| --- | --- |
| system info | OS and kernel details |
| disk space | Filesystem capacity |
| memory | RAM and swap |
| failed services | Failed systemd units |
| system warnings | Recent warnings visible to your Linux user |
| package jq | Installed and candidate package versions |
| install jq | Confirmation for an allowlisted package install |

Offline mode uses the phrases above directly. A saved provider can interpret natural language and select a supported action. Actions run as structured argument lists inside the Kali guest. The Results panel shows the exit status and command output and can download that output as text. Read-only processes can be stopped. Installs require a separate confirmation and existing non-interactive authorization for the specific package operation. If sudo denies authorization, the result shows the error. The app itself runs as your normal user.

## Share a connected PC screen

The Workbench server listens only on loopback. Enable an authenticated SSH service on the Kali VM and use a network where the PC can reach that service, such as VMware host-only networking. On the sharing PC, open PowerShell or Terminal and keep this connection running, replacing the username and VM address.

```sh
ssh -N -L 127.0.0.1:8765:127.0.0.1:8765 kali@KALI_VM_IP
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

Run the verification suite from the project root with `.venv/bin/python -m unittest -v`. To change the operator port or state directory, set `WORKBENCH_PORT` or `WORKBENCH_STATE` before startup. The Workbench is designed as a single-operator local application.
