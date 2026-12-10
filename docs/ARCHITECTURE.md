# Architecture

## Components

```mermaid
flowchart LR
  subgraph Browser
    UI[React UI<br/>state machine, transcript,<br/>mic meter, metrics]
  end
  subgraph Server["GPU server (Docker Compose, host network)"]
    Caddy[Caddy :443<br/>TLS, static UI, /api proxy,<br/>blocks /internal]
    BE[App backend :8000 loopback<br/>FastAPI + SQLite/PostgreSQL]
    subgraph W1["OpenAvatarChat worker-1 :8282 loopback"]
      RTC1[fastrtc / aiortc<br/>RtcClient]
      VAD1[Silero duplex VAD<br/>+ Smart-Turn EOU]
      ASR1[Whisper or SenseVoice]
      STD1[SemanticTurnDetector<br/>+ InterruptHandler]
      LLM1[LLMProvider handler]
      TTS1[MiniMax TTS handler]
      AV1[FlashHead or MuseTalk]
    end
    W2["worker-2 :8283 (optional)"]
    TURN[coturn :3478]
  end
  MM[(MiniMax API<br/>LLM + Speech)]
  QW[(Qwen via vLLM<br/>optional)]

  UI -- HTTPS REST --> Caddy --> BE
  BE -- "POST /webrtc/offer (webrtc_id issued by backend)" --> RTC1
  RTC1 -- "GET session config / POST transcript, metrics<br/>(X-Internal-Token)" --> BE
  UI <-. "WebRTC: mic up, avatar audio+video down,<br/>data channel 'text'" .-> RTC1
  UI <-. relay .-> TURN <-. relay .-> RTC1
  RTC1 --> VAD1 --> ASR1 --> STD1 --> LLM1 --> TTS1 --> AV1 --> RTC1
  LLM1 --> MM
  LLM1 -.-> QW
  TTS1 --> MM
  BE --> W2
```

## Request flow for one turn

1. The browser sends microphone audio over WebRTC (echo cancellation and noise
   suppression on). It also sends a 64×64, 2 fps blank video track, because fastrtc's
   `audio-video send-receive` mode only attaches the server's video track when the
   client sends one. The user's camera is never opened.
2. The **Silero duplex VAD** detects speech start and end (configurable thresholds:
   2.0 s end-of-turn, ~0.3 s early end). **Smart-Turn** adds end-of-utterance detection.
3. **ASR** turns the speech segment into text as soon as the VAD closes it (Whisper
   large-v3-turbo via faster-whisper, or SenseVoice). Likely hallucinations on noise
   are rejected.
4. **SemanticTurnDetector** passes the text on as `HUMAN_TEXT`. If the avatar was
   speaking when the user started, it raises an interrupt instead (see below).
5. The **LLMProvider handler** builds the prompt: system prompt, session instructions,
   a summary of older turns and recent turns within a token budget. It then streams
   the answer and strips any `<think>` reasoning.
6. The **MiniMax TTS handler** cuts the token stream into sentences. The first
   sentence is cut early at a clause boundary to reduce latency. Each sentence is
   synthesised with T2A v2 HTTP streaming as raw 24 kHz PCM16, so no transcoding is
   needed, and emitted as float32 audio.
7. **FlashHead** (or MuseTalk) generates frames synchronised to that audio. The RTC
   client's `output_video_fps` is set to the avatar fps for correct timestamps.
8. fastrtc/aiortc streams H.264 video and audio to the browser. Transcript echoes and
   playback signals (`stream_begin`, `stream_end`, `stream_cancel`) go over the data
   channel.

## Interruption

- **By voice (duplex):** the VAD tags speech that starts while the avatar is speaking
  (`avatar_was_speaking_at_stream_start`). On the early end (~0.3 s pause), ASR
  produces text and SemanticTurnDetector emits `INTERRUPT`. The **InterruptHandler**
  then calls `cancel_stream_chain` on the active playback, which sends
  `STREAM_CANCEL` to every stream in the chain.
  - The LLM handler stops reading the provider stream, stores only the text produced
    so far (marked "interrupted") and never finishes the cancelled stream.
  - The TTS handler stops reading the HTTP stream, drops queued sentences, writes no
    more audio and no end frame, and ignores any late text from the cancelled
    response. That last case was a real bug, caught by `test_tts_cancel_*`.
  - The avatar handler's output stream is cancelled, and the browser receives
    `stream_cancel` for `client_playback`.
  - A pure stop command ("stop", "wait") stops without a reply. Anything else
    (e.g. "Wait, I have another question") is answered. Optionally a fast
    non-reasoning model (`INTERRUPT_JUDGE_API_URL`) can classify the intent.
- **By button:** the UI sends `{"header":{"name":"Interrupt"}}` on the data
  channel, which triggers the same cancellation path.

This is real cancellation of generation, not muting.

## Sessions, ownership and capacity

- The **app session** (`conversation_sessions`) belongs to one user. Every endpoint
  checks ownership and returns 404 for other users' sessions.
- Each WebRTC connection gets an unguessable `webrtc_id` (128-bit) issued by the
  backend and recorded in `oac_connections`. It is injected into the offer forwarded
  to the worker and becomes the OpenAvatarChat session id. Workers resolve it
  through the internal API to get session instructions and prior transcript, so
  context survives reconnects.
- **Capacity:** MuseTalk and FlashHead run with `concurrent_limit: 1` (official
  guidance), so one worker process serves one live session. The backend assigns
  sessions to free, healthy workers, up to `MAX_CONCURRENT_SESSIONS`. When none is
  free, the session is **queued** (FIFO, with position shown to the user) and
  promoted when a slot frees.
- **Duplicate prevention:** one live session per user. Starting another returns 409
  with an option to end the other one.
- **Cleanup** (every 10 s): no heartbeat for 45 s, queue abandoned, not connected
  within 90 s, or maximum duration reached all end the session and free the slot.
  Closing the tab ends the session with a keep-alive request.

## Security

- All model and TURN secrets stay in the server `.env`. The browser only receives a
  JWT and short-lived TURN REST credentials (HMAC-SHA1 of coturn's shared secret).
- Only Caddy (80/443) and coturn (3478, relay range 49160–49360/udp) are public. The
  backend and workers bind to 127.0.0.1, and `/internal/*` is blocked at the proxy
  and protected by a shared token.
- Passwords are hashed with scrypt; JWTs use HS256. There are rate limits on auth,
  session creation and signalling, CORS restricted to the app origin, and security
  headers including a CSP.
- Production start-up is refused if `APP_SECRET_KEY` or `APP_INTERNAL_TOKEN` is weak.
- No microphone audio is stored: Whisper keeps it only in memory per utterance, and
  the SenseVoice wrapper disables the stock handler's `dump_talk_audio.pcm`.
- coturn may only relay to this server's own addresses; private ranges are denied.

## Data model

`users`, `conversation_sessions`, `oac_connections`, `transcript_messages`,
`metric_events`. The default database is SQLite (single server); use PostgreSQL
via `DATABASE_URL` if needed. Tables are created at start-up; there are no
migrations yet.
