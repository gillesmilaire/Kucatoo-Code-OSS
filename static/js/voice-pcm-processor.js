/**
 * AudioWorklet processor for Voice Chat (STS) mic capture.
 *
 * Taps the microphone stream at 16 kHz / 16-bit mono and emits raw PCM
 * chunks (~100ms = 3200 bytes = 1600 samples) via postMessage. The main
 * thread base64-encodes each chunk and sends it as an
 * input_audio_buffer.append event to the Qwen Omni WebSocket.
 *
 * Registered from app.js via:
 *   await audioContext.audioWorklet.addModule('/static/js/voice-pcm-processor.js')
 *   const node = new AudioWorkletNode(audioContext, 'voice-pcm-processor')
 *
 * The processor downsamples from the AudioContext's native rate (usually
 * 48kHz) to 16kHz by simple decimation (factor 3), which is adequate for
 * speech — the browser's echoCancellation/noiseSuppression AGC handles
 * the quality. A proper resampler would be cleaner but this keeps the
 * worklet dependency-free.
 */
class VoicePcmProcessor extends AudioWorkletProcessor {
    constructor() {
        super();
        this._buffer = [];          // accumulated Float32 samples at 16kHz
        this._chunkSize = 1600;     // 100ms at 16kHz
    }

    process(inputs) {
        const input = inputs[0];
        if (!input || !input[0]) return true;
        const channel = input[0];   // mono (first channel)

        // Downsample: the AudioContext runs at its native rate (typically
        // 48000). We decimate by 3 to reach 16000. If the context is
        // already 16000, ratio is 1 (no decimation).
        const ratio = Math.round(sampleRate / 16000) || 1;
        for (let i = 0; i < channel.length; i += ratio) {
            this._buffer.push(channel[i]);
        }

        // Emit chunks when we have enough samples.
        while (this._buffer.length >= this._chunkSize) {
            const chunk = this._buffer.splice(0, this._chunkSize);
            // Convert Float32 [-1,1] to Int16 PCM.
            const pcm = new Int16Array(chunk.length);
            for (let i = 0; i < chunk.length; i++) {
                const s = Math.max(-1, Math.min(1, chunk[i]));
                pcm[i] = s < 0 ? s * 0x8000 : s * 0x7FFF;
            }
            // Transfer the underlying buffer (zero-copy) to the main thread.
            this.port.postMessage(pcm.buffer, [pcm.buffer]);
        }
        return true;
    }
}

registerProcessor('voice-pcm-processor', VoicePcmProcessor);
