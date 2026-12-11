const code = new URLSearchParams(location.hash.slice(1)).get('code');
const start = document.getElementById('start');
const end = document.getElementById('end');
const status = document.getElementById('shareStatus');
const preview = document.getElementById('preview');
const canvas = document.createElement('canvas');
const context = canvas.getContext('2d');
let capture;

async function upload(blob, signal) {
    const response = await fetch('/api/share', {
        method: 'POST', headers: {Authorization: 'Bearer ' + code}, body: blob, signal,
    });
    if (!response.ok) throw new Error('Pairing is unavailable. Request a new link.');
}

function stop(reason = 'Sharing stopped.') {
    const current = capture;
    if (!current) return;
    capture = null;
    current.controller.abort();
    current.stream.getTracks().forEach(track => track.stop());
    preview.srcObject = null;
    preview.hidden = true;
    end.disabled = true;
    status.textContent = reason;
    upload(new Blob(), AbortSignal.timeout(2500)).catch(() => {}).finally(() => {
        start.disabled = false;
    });
}

async function frame(current) {
    if (capture !== current) return;
    try {
        if (preview.videoWidth) {
            const scale = Math.min(1, 1280 / preview.videoWidth, 900 / preview.videoHeight);
            canvas.width = Math.round(preview.videoWidth * scale);
            canvas.height = Math.round(preview.videoHeight * scale);
            context.drawImage(preview, 0, 0, canvas.width, canvas.height);
            const blob = await new Promise(resolve => canvas.toBlob(resolve, 'image/jpeg', 0.64));
            if (blob && capture === current) {
                await upload(blob, AbortSignal.any([current.controller.signal, AbortSignal.timeout(5000)]));
            }
        }
        setTimeout(() => frame(current), 450);
    } catch (error) {
        if (capture === current) stop(error.message);
    }
}

start.onclick = async () => {
    start.disabled = true;
    try {
        const stream = await navigator.mediaDevices.getDisplayMedia({video: true, audio: false});
        capture = {stream, controller: new AbortController()};
        stream.getVideoTracks()[0].addEventListener('ended', () => stop(), {once: true});
        preview.srcObject = stream;
        preview.hidden = false;
        end.disabled = false;
        status.textContent = 'Your selected screen is being shared.';
        await preview.play();
        if (capture) void frame(capture);
    } catch (error) {
        if (capture) stop(error.message);
        else {
            status.textContent = error.message;
            start.disabled = false;
        }
    }
};
end.onclick = () => stop();
if (!code || !navigator.mediaDevices?.getDisplayMedia) {
    start.disabled = true;
    status.textContent = 'Open a valid pairing link in a desktop browser that supports screen sharing.';
}
