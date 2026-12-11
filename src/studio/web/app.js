const byId = id => document.getElementById(id);
let job = null;
let previousRequest = "";
let device = null;
let screenUrl = null;
let noticeTimer;
let lastState = null;
function updateIndicators(state) {
    lastState = state;
    byId('connectionLight').className = 'indicator online';
    byId('connectionLabel').textContent = 'Machine connected';
    byId('machineLabel').textContent = state.host;
    byId('reportStat').textContent = state.reports.length;
    byId('deviceStat').textContent = state.devices.length;
    byId('modeStat').textContent = byId('provider').value ? 'AI selected' : 'Offline';
}
function connectionError(error) {
    byId('connectionLight').className = 'indicator offline';
    byId('connectionLabel').textContent = 'Disconnected';
    byId('machineLabel').textContent = 'Check the local server';
    notify(error.message);
}

async function request(path, body) {
    const options = body === undefined ? {} : {
        method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body),
    };
    const response = await fetch('/api/' + path, options);
    const result = await response.json();
    if (!response.ok) throw new Error(result.error);
    return result;
}

function notify(message) {
    const notice = byId('notice');
    notice.textContent = message;
    notice.hidden = false;
    clearTimeout(noticeTimer);
    noticeTimer = setTimeout(() => { notice.hidden = true; }, 5000);
}

function button(label, handler) {
    const element = document.createElement('button');
    element.type = 'button';
    element.className = 'quiet';
    element.textContent = label;
    element.onclick = () => Promise.resolve().then(handler).catch(error => notify(error.message));
    return element;
}

function row(label, ...actions) {
    const entry = document.createElement('li');
    const title = document.createElement('span');
    title.textContent = label;
    entry.append(title, ...actions);
    return entry;
}

function desktopLink(url) {
    const anchor = document.createElement('a');
    anchor.href = url;
    anchor.target = '_blank';
    anchor.rel = 'noopener noreferrer';
    anchor.textContent = 'Control';
    return anchor;
}

function panel(screen) {
    byId('outputPane').hidden = screen;
    byId('screenPane').hidden = !screen;
    byId('outputTab').setAttribute('aria-pressed', String(!screen));
    byId('screenTab').setAttribute('aria-pressed', String(screen));
}

async function refresh() {
    const state = await request('state');
    const provider = byId('provider');
    const selected = localStorage.getItem('kalivibe-provider') ?? state.default_profile ?? provider.value;
    provider.replaceChildren(new Option('Offline shortcuts', ''),
        ...state.profiles.map(([id, name, , , kind]) => new Option(kind === "ollama" ? name + " · local" : name, id)));
    provider.value = state.profiles.some(([id]) => id === selected) ? selected : '';
    byId('profileList').replaceChildren(...state.profiles.map(([id, name, endpoint, model, kind]) =>
        id === 'environment' ? row(name + ' · ' + model + ' (configured in .env)') : row(name + ' · ' + model, button('Edit', () => {
            const form = byId('profile');
            form.reset();
            for (const [key, value] of Object.entries({id, name, endpoint, model, kind})) {
                form.elements.namedItem(key).value = value;
            }
            form.elements.namedItem('key').placeholder = 'Leave blank to keep saved key';
            providerFields();
        }), button('Delete', async () => {
            if (!confirm('Delete this saved profile?')) return;
            await request('delete-profile', {id});
            resetProfile();
            await refresh();
        }))));
    byId('devices').replaceChildren(...state.devices.map(item =>
        row(item.name + ' · ' + item.status,
            button('View', () => {
                device = item.id;
                panel(true);
                return updateScreen();
            }),
            ...(item.desktop ? [desktopLink(item.desktop)] : []),
            button('Revoke', async () => {
                await request('revoke', {id: item.id});
                if (device === item.id) {
                    device = null;
                    await updateScreen();
                }
                if (byId('link').dataset.id === item.id) byId('invite').hidden = true;
                await refresh();
            }))));
    if (!state.devices.length) byId('devices').append(row('No paired devices'));
    byId('events').replaceChildren(...state.events.map(([time, action, detail]) =>
        row(new Date(time * 1000).toLocaleTimeString() + ' · ' + action + ' · ' + detail)));
    if (!state.events.length) byId('events').append(row('No activity yet'));
    byId('runtime').textContent = state.host;
    updateIndicators(state);
    byId('reports').replaceChildren(...state.reports.map(([id, time, action, status]) =>
        row(action + ' · ' + status + ' · ' + new Date(time * 1000).toLocaleString(),
            button('Open', async () => {
                if (job) throw new Error('Wait for the current task to finish.');
                const report = await request('reports/' + id);
                if (job) return;
                panel(false);
                byId('status').textContent = report.status;
                byId('output').textContent = report.output || 'No output.';
                byId('download').hidden = false;
            }))));
    if (!state.reports.length) byId('reports').append(row('No saved results yet'));
}

function bubble(role, message) {
    const turn = document.createElement('div');
    turn.className = 'bubble ' + role;
    turn.textContent = message;
    const conversation = byId('conversation');
    conversation.append(turn);
    conversation.scrollTop = conversation.scrollHeight;
    return turn;
}

async function send(message) {
    if (!message.trim() || byId('chat').querySelector('button').disabled) return;
    if (job) { notify('Wait for the active task or stop it first.'); return; }
    const submit = byId('chat').querySelector('button');
    submit.disabled = true;
    bubble('user', message);
    const turn = bubble('assistant', 'Working…');
    try {
        const data = await request('chat', {message, previous: previousRequest, id: byId('provider').value});
        if (!/^(do it|do it for me|run it|run it again)[?.!]*$/i.test(message.trim())) {
            previousRequest = message;
        }
        turn.textContent = data.reply;
        if (data.approval) {
            const approve = button('Approve install of ' + data.package, async () => {
                approve.disabled = true;
                try {
                    const result = await request('approve', {id: data.approval});
                    approve.textContent = 'Approved';
                    await showJob(result.job, false);
                } catch (error) {
                    approve.disabled = false;
                    throw error;
                }
            });
            turn.append(document.createElement('br'), approve);
        }
        if (data.job) await showJob(data.job);
    } catch (error) {
        turn.textContent = error.message;
    } finally {
        submit.disabled = false;
    }
}

async function showJob(id, cancellable = true) {
    job = id;
    panel(false);
    byId('status').textContent = 'Running';
    byId('taskStat').textContent = 'Running';
    byId('output').textContent = 'Waiting for the command to finish…';
    byId('stop').hidden = !cancellable;
    byId('download').hidden = true;
}

async function updateJob() {
    if (!job) return;
    const id = job;
    const result = await request('jobs/' + id);
    if (id !== job) return;
    byId('status').textContent = result.step || result.status;
    if (result.status === 'running') {
        if (result.output) byId('output').textContent = result.output;
        return;
    }
    byId('output').textContent = result.output || 'No output.';
    byId('stop').hidden = true;
    byId('download').hidden = false;
    job = null;
    byId('taskStat').textContent = result.status;
    bubble('assistant', 'Task finished: ' + result.status + '. Review the real command output in the Task output panel.');
    await refresh();
}

async function updateScreen() {
    const image = byId('screen');
    const note = byId('screenNote');
    const id = device;
    const response = id ? await fetch('/api/screen/' + id) : null;
    const next = response?.ok ? URL.createObjectURL(await response.blob()) : null;
    if (device !== id) {
        if (next) URL.revokeObjectURL(next);
        return;
    }
    if (screenUrl) URL.revokeObjectURL(screenUrl);
    screenUrl = next;
    image.hidden = !next;
    note.hidden = Boolean(next);
    note.textContent = id ? 'Waiting for the device to share its screen.' : 'Select a sharing device below.';
    if (next) image.src = next;
    else image.removeAttribute('src');
}

function providerFields() {
    const form = byId('profile');
    const kind = form.elements.namedItem('kind').value;
    const local = kind === 'ollama';
    const preset = kind === 'openai';
    const name = form.elements.namedItem('name');
    const model = form.elements.namedItem('model');
    const key = form.elements.namedItem('key');
    name.required = !preset;
    name.placeholder = preset ? 'OpenAI' : 'My chatbot';
    model.placeholder = preset ? 'gpt-4.1-mini (default)' : 'Auto-select a model';
    key.required = preset && !form.elements.namedItem('id').value;
    key.placeholder = form.elements.namedItem('id').value ? 'Leave blank to keep saved key' :
        (preset ? 'OpenAI API key' : 'API key if required');
    const endpoint = form.elements.namedItem('endpoint');
    endpoint.disabled = preset;
    byId('endpointLabel').hidden = preset;
    endpoint.placeholder = local ? 'http://127.0.0.1:11434' : 'https://api.example.com/v1';
    byId('endpointCaption').textContent = local ? 'Ollama address (optional)' : 'Custom API base URL';
    byId('keyLabel').hidden = local;
    form.elements.namedItem('key').disabled = local;
    byId('discover').hidden = !local;
    byId('modelStatus').hidden = true;
    byId('localModels').replaceChildren();
}

function resetProfile() {
    const form = byId('profile');
    form.reset();
    form.elements.namedItem('id').value = '';
    form.elements.namedItem('kind').value = 'openai';
    providerFields();
}

byId('chat').onsubmit = event => {
    event.preventDefault();
    const input = byId('message');
    const message = input.value;
    input.value = '';
    void send(message);
};
for (const shortcut of document.querySelectorAll('[data-task]')) {
    shortcut.onclick = () => send(shortcut.dataset.task);
}
byId('provider').onchange = event => {
    localStorage.setItem('kalivibe-provider', event.target.value);
    if (lastState) updateIndicators(lastState);
};
byId('clearChat').onclick = () => {
    if (job || byId('chat').querySelector('button').disabled) return notify('Finish the current task first.');
    previousRequest = '';
    byId('conversation').replaceChildren();
    bubble('assistant', 'New conversation started. What would you like to check?');
    byId('message').focus();
};
for (const item of document.querySelectorAll('nav .nav-item')) {
    item.addEventListener('click', () => {
        document.querySelectorAll('nav .nav-item').forEach(link => link.classList.toggle('active', link === item));
    });
}
byId('outputTab').onclick = () => panel(false);
byId('screenTab').onclick = () => { panel(true); updateScreen().catch(error => notify(error.message)); };
byId('stop').onclick = () => request('stop', {id: job}).catch(error => notify(error.message));
byId('download').onclick = () => {
    const link = document.createElement('a');
    link.download = 'kalivibe-task-output.txt';
    link.href = URL.createObjectURL(new Blob([byId('output').textContent], {type: 'text/plain'}));
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 1000);
};
byId('settings').onclick = () => byId('profiles').showModal();
byId('close').onclick = () => byId('profiles').close();
byId('newProfile').onclick = event => {
    event.preventDefault();
    resetProfile();
};
byId('profile').elements.namedItem('kind').onchange = () => {
    const form = byId('profile');
    for (const field of ['endpoint', 'model', 'key']) form.elements.namedItem(field).value = '';
    providerFields();
};
byId('discover').onclick = async () => {
    const form = byId('profile');
    const endpoint = form.elements.namedItem('endpoint').value;
    const status = byId('modelStatus');
    const discover = byId('discover');
    discover.disabled = true;
    status.hidden = false;
    status.textContent = 'Looking for installed models…';
    try {
        const {models} = await request('ollama-models', {endpoint});
        if (discover.hidden || endpoint !== form.elements.namedItem('endpoint').value) return;
        byId('localModels').replaceChildren(...models.map(model => new Option(model)));
        if (models.length === 1) form.elements.namedItem('model').value = models[0];
        status.textContent = models.length ? 'Installed models: ' + models.join(', ') :
            'No local models found. Download a model with Ollama first.';
    } catch (error) {
        if (!discover.hidden) status.textContent = error.message;
    } finally {
        discover.disabled = false;
    }
};
byId('profile').onsubmit = async event => {
    event.preventDefault();
    try {
        const {id} = await request('profile', Object.fromEntries(new FormData(event.currentTarget)));
        resetProfile();
        localStorage.setItem('kalivibe-provider', id);
        byId('provider').value = id;
        await refresh();
        notify('Profile saved.');
    } catch (error) { notify(error.message); }
};
byId('pair').onsubmit = async event => {
    event.preventDefault();
    try {
        const data = await request('pair', {name: byId('deviceName').value, desktop: byId('desktop').value});
        byId('link').value = data.url;
        byId('link').dataset.id = data.id;
        byId('invite').hidden = false;
        byId('deviceName').value = '';
        byId('desktop').value = '';
        await refresh();
    } catch (error) { notify(error.message); }
};
byId('copy').onclick = () => navigator.clipboard.writeText(byId('link').value)
    .then(() => notify('Pairing link copied.')).catch(() => byId('link').select());

async function boot() {
    try { await refresh(); } catch (error) { connectionError(error); }
    const poll = async () => {
        try {
            await updateJob();
            if (!byId('screenPane').hidden) await updateScreen();
        } catch (error) { notify(error.message); }
        setTimeout(poll, 650);
    };
    setTimeout(poll, 650);
    setInterval(() => {
        if (!byId('profiles').open) refresh().catch(connectionError);
    }, 4000);
}
resetProfile();
boot().catch(connectionError);
