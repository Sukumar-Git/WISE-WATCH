// R3 video sources. Each one gives back { video, stream, live, label, stop() }:
//   webcam : MediaDevices.getUserMedia
//   whep   : an RTSP camera, through a gateway on your own network (go2rtc, MediaMTX) that serves WebRTC (WHEP)
//   url    : a direct video address (mp4/webm; HLS only where the browser plays it, e.g. Safari)
//   sample : a WiseWatch sample video, looped like a live camera (for demos without a camera)
// The video only travels camera -> this browser. Nothing here sends video anywhere.

function makeVideo() {
  const v = document.createElement("video");
  v.muted = true; v.playsInline = true; v.autoplay = true; v.crossOrigin = "anonymous";
  return v;
}
const ready = v => new Promise((res, rej) => {
  if (v.readyState >= 2 && v.videoWidth) return res();
  const ok = () => { if (v.videoWidth) { cleanup(); res(); } };
  const bad = () => { cleanup(); rej(new Error("The video could not be played")); };
  const cleanup = () => { v.removeEventListener("loadeddata", ok); v.removeEventListener("playing", ok); v.removeEventListener("error", bad); clearTimeout(timer); };
  const timer = setTimeout(() => { cleanup(); rej(new Error("No picture arrived after 15 seconds")); }, 15000);
  v.addEventListener("loadeddata", ok); v.addEventListener("playing", ok); v.addEventListener("error", bad);
});

export async function listCameras() {
  try { return (await navigator.mediaDevices.enumerateDevices()).filter(d => d.kind === "videoinput"); } catch { return []; }
}

export async function openWebcam(video, deviceId) {
  if (!navigator.mediaDevices?.getUserMedia) throw new Error("This browser cannot reach a camera here. Use http://127.0.0.1:8000 or https.");
  const stream = await navigator.mediaDevices.getUserMedia({ video: deviceId ? { deviceId: { exact: deviceId } } : { width: { ideal: 1280 }, height: { ideal: 720 } }, audio: false });
  const v = video || makeVideo();
  v.srcObject = stream; await v.play().catch(() => {}); await ready(v);
  const label = stream.getVideoTracks()[0]?.label || "Webcam";
  return { video: v, stream, live: true, label, stop: () => { stream.getTracks().forEach(t => t.stop()); v.srcObject = null; } };
}

function iceDone(pc, ms = 2500) {
  return new Promise(res => {
    if (pc.iceGatheringState === "complete") return res();
    const t = setTimeout(res, ms);
    pc.addEventListener("icegatheringstatechange", () => { if (pc.iceGatheringState === "complete") { clearTimeout(t); res(); } });
  });
}

export async function openWhep(video, url) {
  if (!/^https?:\/\//i.test(url)) throw new Error("Paste the WebRTC (WHEP) address of your gateway, starting with http:// or https://");
  const pc = new RTCPeerConnection({ iceServers: [] });   // LAN only: no STUN/TURN, so nothing leaves your network
  pc.addTransceiver("video", { direction: "recvonly" });
  const stream = new MediaStream();
  pc.ontrack = e => stream.addTrack(e.track);
  await pc.setLocalDescription(await pc.createOffer());
  await iceDone(pc);
  const res = await fetch(url, { method: "POST", headers: { "Content-Type": "application/sdp" }, body: pc.localDescription.sdp });
  if (!res.ok) { pc.close(); throw new Error(`The gateway answered ${res.status}`); }
  await pc.setRemoteDescription({ type: "answer", sdp: await res.text() });
  const v = video || makeVideo();
  v.srcObject = stream; await v.play().catch(() => {}); await ready(v);
  return { video: v, stream, live: true, label: "RTSP via WebRTC", stop: () => { pc.close(); v.srcObject = null; } };
}

export async function openUrl(video, url) {
  const v = video || makeVideo();
  v.crossOrigin = "anonymous";   // otherwise the picture cannot be read for detection
  v.src = url; v.loop = true; await v.play().catch(() => {}); await ready(v);
  return { video: v, stream: null, live: false, label: "Video address", stop: () => { v.removeAttribute("src"); v.load(); } };
}

export async function openSample(video, name) {
  const res = await fetch(`/api/r1/samples/${name}`);
  if (!res.ok) throw new Error(`Sample ${name}: ${res.status}`);
  const objUrl = URL.createObjectURL(await res.blob());
  const v = video || makeVideo();
  v.src = objUrl; v.loop = true; await v.play().catch(() => {}); await ready(v);
  return { video: v, stream: null, live: false, label: `Sample ${name} (looped)`, stop: () => { v.removeAttribute("src"); v.load(); URL.revokeObjectURL(objUrl); } };
}

// The stream to record a clip from.
export function recordableStream(src) {
  if (src.stream) return src.stream;
  const v = src.video;
  return v.captureStream ? v.captureStream() : v.mozCaptureStream();
}
