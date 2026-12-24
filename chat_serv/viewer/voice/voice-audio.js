/* Microphone capture and speaker playback shared by the editor and built-in chat. */
"use strict";

// Enough for the first chunk to be scheduled before its start time has passed.
const VOICE_PLAY_LEAD_SECONDS = 0.03;

function bytesToBase64(buffer) {
  const bytes = new Uint8Array(buffer);
  let text = "";
  for (let i = 0; i < bytes.length; i++) text += String.fromCharCode(bytes[i]);
  return btoa(text);
}

/** 16-bit samples in base64, as floats for the speaker. */
function base64ToFloats(data) {
  const text = atob(data);
  const count = Math.floor(text.length / 2);
  const out = new Float32Array(count);
  for (let i = 0; i < count; i++) {
    const low = text.charCodeAt(2 * i);
    const high = text.charCodeAt(2 * i + 1);
    const value = (high << 8) | low;
    out[i] = (value >= 0x8000 ? value - 0x10000 : value) / 0x8000;
  }
  return out;
}

class VoiceCall {
  /** `info` is root's answer to `call_info`: the rates of the audio each way. */
  constructor(jobId, sendAudio, info) {
    this.jobId = jobId;
    this.sendAudio = sendAudio;
    this.info = info;
    this.stream = null;
    this.closed = false;
    this.capture = null;
    this.speaker = null;
    this.playing = new Set();
    this.nextStart = 0;
  }

  /** Open the speaker and the microphone. Asked before the call starts, so a refusal starts nothing. */
  async open() {
    // At the hardware's rate. A buffer at any other rate is resampled as it plays.
    this.speaker = new AudioContext();
    this.capture = new AudioContext();
    // A browser may leave a context suspended when too much has happened since the click.
    this.speaker.resume();
    this.capture.resume();
    this.stream = await navigator.mediaDevices.getUserMedia({
      audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
    });
    if (this.closed) {
      for (const track of this.stream.getTracks()) track.stop();
      return;
    }
    await this.capture.audioWorklet.addModule("voice-worklet.js");
    if (this.closed) return;
    const node = new AudioWorkletNode(this.capture, "voice-capture", { processorOptions: { rate: this.info.input_rate } });
    node.port.onmessage = (ev) => this.sendAudio(bytesToBase64(ev.data));
    this.capture.createMediaStreamSource(this.stream).connect(node);
    // Some browsers run a node only when it reaches the output. It writes nothing there.
    node.connect(this.capture.destination);
  }

  play(data) {
    const samples = base64ToFloats(data);
    if (!samples.length) return;
    const buffer = this.speaker.createBuffer(1, samples.length, this.info.output_rate);
    buffer.copyToChannel(samples, 0);
    const source = this.speaker.createBufferSource();
    source.buffer = buffer;
    source.connect(this.speaker.destination);
    const at = Math.max(this.speaker.currentTime + VOICE_PLAY_LEAD_SECONDS, this.nextStart);
    source.onended = () => this.playing.delete(source);
    source.start(at);
    this.playing.add(source);
    this.nextStart = at + buffer.duration;
  }

  /** Stop what is queued to play, because the visitor has started talking over it. */
  silence() {
    for (const source of this.playing) source.stop();
    this.playing.clear();
    this.nextStart = 0;
  }

  close() {
    if (this.closed) return;
    this.closed = true;
    if (this.stream) for (const track of this.stream.getTracks()) track.stop();
    for (const context of [this.capture, this.speaker]) if (context) context.close();
  }
}
