import { $, button, field, node, pane, showPanel } from "./ui.js";

export function liveVoicePanel() {
  const panel = node("div", null, "panel-grid");
  const [voiceLabel, voice] = field("Gemini voice", { type: "select", choices: ["Kore", "Puck", "Aoede"], value: "Kore" });
  const status = pane("Your microphone audio is streamed to Gemini during the call.");
  status.setAttribute("role", "status");
  const subtitles = node("p");
  const orb = node("div", null, "voice-orb");
  orb.hidden = true;
  panel.append(orb, status, voiceLabel, subtitles);

  let audio;
  let microphone;
  let socket;
  let stopping = false;
  let nextAudio = 0;
  let generation = 0;
  const playback = new Set();

  function interrupt() {
    for (const source of playback) {
      try { source.stop(); } catch { /* already ended */ }
    }
    playback.clear();
    nextAudio = audio?.currentTime || 0;
  }

  function stop(message = "Live voice ended.") {
    generation += 1;
    interrupt();
    stopping = true;
    if (socket && socket.readyState <= WebSocket.OPEN) socket.close();
    microphone?.getTracks().forEach(track => track.stop());
    audio?.close().catch(() => {});
    socket = null;
    microphone = null;
    audio = null;
    orb.hidden = true;
    status.textContent = message;
    start.disabled = false;
  }

  function appendAudio(data) {
    if (!audio || data.byteLength < 2 || data.byteLength % 2) return;
    const pcm = new DataView(data);
    const buffer = audio.createBuffer(1, data.byteLength / 2, 24000);
    const samples = buffer.getChannelData(0);
    for (let index = 0; index < samples.length; index += 1) samples[index] = pcm.getInt16(index * 2, true) / 32768;
    if (nextAudio > audio.currentTime + 5) interrupt();
    const source = audio.createBufferSource();
    source.buffer = buffer;
    source.connect(audio.destination);
    const startAt = Math.max(audio.currentTime + 0.02, nextAudio);
    source.start(startAt);
    nextAudio = startAt + buffer.duration;
    playback.add(source);
    source.onended = () => playback.delete(source);
  }

  const start = button("Start live voice", async () => {
    const attempt = ++generation;
    stopping = false;
    start.disabled = true;
    status.textContent = "Waiting for microphone permission…";
    try {
      const context = new AudioContext();
      audio = context;
      await context.resume();
      const stream = await navigator.mediaDevices.getUserMedia({ audio: {
        channelCount: 1, echoCancellation: true, noiseSuppression: true,
      } });
      if (attempt !== generation) {
        stream.getTracks().forEach(track => track.stop());
        return;
      }
      microphone = stream;
      await context.audioWorklet.addModule("/assets/voice-capture.js");
      if (attempt !== generation) return;
      const destination = new URL("/api/voice/live", location.href);
      destination.protocol = location.protocol === "https:" ? "wss:" : "ws:";
      destination.searchParams.set("voice", voice.value);
      const relay = new WebSocket(destination);
      socket = relay;
      relay.binaryType = "arraybuffer";
      status.textContent = "Connecting to Gemini Live…";
      relay.onmessage = event => {
        if (event.data instanceof ArrayBuffer) { appendAudio(event.data); return; }
        const message = JSON.parse(event.data);
        if (message.type === "ready") {
          const capture = new AudioWorkletNode(context, "nexa-capture");
          const muted = context.createGain();
          muted.gain.value = 0;
          context.createMediaStreamSource(stream).connect(capture).connect(muted).connect(context.destination);
          capture.port.onmessage = chunk => {
            if (relay.readyState === WebSocket.OPEN && relay.bufferedAmount < 64000) relay.send(chunk.data);
          };
          orb.hidden = false;
          status.textContent = "Listening. You can speak over the assistant to interrupt.";
        } else if (message.type === "interrupted") {
          interrupt();
        } else if (message.type === "heard" || message.type === "reply") {
          subtitles.textContent = (message.type === "heard" ? "You · " : "Nexa · ") + message.text;
        } else if (message.type === "error" || message.type === "status") {
          stop(message.text);
        }
      };
      relay.onerror = () => { if (!stopping) stop("Could not connect to Gemini Live."); };
      relay.onclose = () => { if (!stopping) stop(); };
    } catch {
      if (attempt === generation) stop("Microphone access or audio processing is unavailable.");
    }
  }, "primary");

  $("panel").addEventListener("close", () => stop(), { once: true });
  panel.append(start, button("End session", () => stop()));
  showPanel("Live voice", panel);
}
