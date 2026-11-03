/* The microphone, as the frames a voice call sends.
 *
 * Runs on the browser's audio thread. The page's audio context stays at whatever
 * rate the hardware uses, because a context at another rate cannot take a
 * microphone in every browser, so the resampling to the rate the voice model wants
 * is done here. Each frame is 40 ms of 16-bit samples.
 */

"use strict";

const VOICE_FRAME_SECONDS = 0.04;

class VoiceCapture extends AudioWorkletProcessor {
  constructor(options) {
    super();
    const rate = options.processorOptions.rate;
    this.step = sampleRate / rate;
    // Where the next output sample falls, measured from the start of this block.
    this.position = 0;
    this.previous = 0;
    this.frame = new Int16Array(Math.round(rate * VOICE_FRAME_SECONDS));
    this.filled = 0;
  }

  process(inputs) {
    const channel = inputs[0] && inputs[0][0];
    if (!channel) return true;
    while (this.position < channel.length) {
      const index = Math.floor(this.position);
      const before = index === 0 ? this.previous : channel[index - 1];
      const fraction = this.position - index;
      const sample = before + (channel[index] - before) * fraction;
      const clipped = Math.max(-1, Math.min(1, sample));
      this.frame[this.filled++] = clipped < 0 ? clipped * 0x8000 : clipped * 0x7fff;
      if (this.filled === this.frame.length) {
        this.port.postMessage(this.frame.slice().buffer);
        this.filled = 0;
      }
      this.position += this.step;
    }
    this.position -= channel.length;
    this.previous = channel[channel.length - 1];
    return true;
  }
}

registerProcessor("voice-capture", VoiceCapture);
