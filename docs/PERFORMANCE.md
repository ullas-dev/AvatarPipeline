# Performance report

**No GPU measurements exist yet.** The project was built on a machine without an
NVIDIA GPU. Every number below must be filled in from a real run on the target
server. Do not quote estimates as results.

## What is measured, and where

| Metric | Source | Where to read it |
|---|---|---|
| End of user speech → avatar starts speaking | browser (local mic meter end → `client_playback stream_begin`) | Monitoring: *response_latency* |
| ASR latency | worker (Whisper / SenseVoice decode time) | *asr* |
| LLM time to first token / full answer | worker | *llm_first_token*, *llm_total* |
| TTS time to first audio | worker (response start → first PCM chunk) | *tts_first_audio*, *tts_segment* |
| Avatar rendering | FlashHead/MuseTalk logs (`debug: true`), FPS below | worker logs |
| WebRTC connection time | browser (offer → `connected`) | *webrtc_connect* |
| Start click → first avatar frame | browser | *first_video_frame* |
| Video FPS received | browser `getStats` (30 s averages) | *video_fps*, side panel |
| A/V synchronisation (estimate) | browser: difference of audio vs video jitter-buffer delay | *av_sync_estimate*, side panel |
| Interruption response | browser: button or voice onset → `stream_cancel` | *interrupt_latency* |
| GPU memory and utilisation | worker `nvidia-smi` sample after each answer | Monitoring → Capacity |
| Concurrent sessions | backend | Monitoring → Capacity |

`tests/e2e/e2e_client.py` additionally reports time to first frame, FPS, frozen
frames, text→playback time and interrupt→cancel time.

## Results template

Server: ______ (GPU, driver, CUDA) · Engine: FlashHead lite / MuseTalk · ASR: ______ · LLM: ______ · TTS: ______

| Metric | 1 session p50 | 1 session p95 | 2 sessions p50 | 2 sessions p95 |
|---|---|---|---|---|
| End of speech → avatar speaks | | | | |
| ASR | | | | |
| LLM first token | | | | |
| TTS first audio | | | | |
| WebRTC connect | | | | |
| Video FPS | | | | |
| Interrupt → stop | | | | |
| GPU memory per worker (peak) | | | | |
| GPU utilisation (peak) | | | | |

## Local signalling run (no GPU, test-double workers, for reference only)

| Check | Value |
|---|---|
| Video FPS received (test pattern, 25 fps source) | 25.0–25.1 |
| Identical consecutive frames | 0 % |
| Time to first frame | ~5.3 s (dominated by aiortc ICE gathering over many local Windows network adapters; not representative) |
| Parallel users | 2 connected at once; 3rd queued and promoted |

## Latency levers

| Setting | Effect |
|---|---|
| `VAD_END_DELAY_SAMPLES` | 2 s by default. Lowering it answers sooner but risks cutting users off. |
| `LLM_MODEL=MiniMax-M3.1-Flash`, `LLM_REASONING_EFFORT=low` | Fastest current MiniMax configuration. |
| `MINIMAX_TTS_MODEL=speech-2.6-turbo` | Turbo models have lower latency than HD. |
| Whisper `large-v3-turbo` with `float16` | Use `distil-large-v3` or SenseVoice for lower ASR latency. |
| FlashHead `lite`, or MuseTalk | Lighter avatar models give more FPS headroom. |
