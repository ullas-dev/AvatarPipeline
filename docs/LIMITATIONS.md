# Known limitations

**Not yet verified on GPU hardware.** The live avatar, real MiniMax LLM/TTS
calls, ASR accuracy, lip sync, latency, VRAM and two-users-per-GPU have not been
run. The build machine has no NVIDIA GPU, and no API keys were available. Every
other layer has automated tests (see TESTING.md).

## MiniMax

- **MiniMax-M2 is retired.** MiniMax lists M2 through M2.7 as retired (18 Nov
  2026). The default is `MiniMax-M3.1-Flash` with `reasoning_effort=low`;
  `MiniMax-M4` is configurable.
- MiniMax fixes temperature server-side, so `LLM_TEMPERATURE` only affects Qwen and
  other OpenAI-compatible servers.
- The MiniMax TTS streaming parser accepts both SSE and newline-JSON framing,
  because the docs' examples are ambiguous. It has not been tried against the live
  API yet.

## Avatar engines and capacity

- One FlashHead/MuseTalk worker serves one user (`concurrent_limit: 1`). Two users
  need two worker processes; whether both fit on one 24 GB GPU is unmeasured.
- MuseTalk's expressions and head motion come from the reference video.

## Interruption

- Voice interruption needs about 0.3 s of pause after the interrupting words plus
  ASR time. Without an intent model (`INTERRUPT_JUDGE_API_URL`), backchannels such
  as "mm-hmm" also interrupt.
  - MiniMax M3.1-Flash/M4 cannot be used as the judge: their thinking cannot be
    disabled and the judge allows only 15 tokens.
- Echo: with loudspeakers, browser echo cancellation is the first line of defence.
  The LLM handler also ignores utterances that closely repeat the avatar's last
  answer. Headsets work best.

## WebRTC and transport

- The browser sends a tiny blank video track, because fastrtc needs a client video
  track to attach the avatar video. That costs a few kbit/s.
- Server-side aiortc uses random UDP ports, so behind strict firewalls connections
  go through coturn on 3478. TURN over TLS (5349/443) is not configured.

## Backend

- The backend is a single instance: the rate limiter, worker health and queue lock
  are in-process. There are no database migrations; tables are created at start-up.
- Long-term memory across sessions is deliberately not implemented. Within a
  session, context is kept and restored after reconnects.

## Logging of secrets

OpenAvatarChat logs every handler's configuration at start-up. Our LLM and TTS
handlers hide their API keys from that printout (tested). The stock
SemanticTurnDetector does not: if you set an API key for
`INTERRUPT_JUDGE_API_URL`, it will appear in the worker log. Use a key-less local
endpoint (e.g. vLLM on loopback), or treat worker logs as secret.

## Not implemented

Password reset, e-mail verification, account management UI.
