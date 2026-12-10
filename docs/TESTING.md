# Testing guide

## Automated tests (no GPU needed)

```bash
.venv/Scripts/python -m pytest oac/tests -q          # 49 tests: LLM provider, memory, think filter, MiniMax TTS client,
                                                     # segmenter, Whisper filter, config rendering, LLM+TTS handlers on
                                                     # real OpenAvatarChat data types (needs vendor/ checkout)
cd backend && ../.venv/Scripts/python -m pytest -q   # 18 tests: auth, sessions, isolation, queue, signalling proxy,
                                                     # worker callbacks, alerts, cleanup, TURN creds, admin, prod secrets
cd frontend && npx vitest run && npm run build       # 7 tests + type check
```

Last local run (2026-12-11, Windows, no GPU): **49 + 18 + 7 passed**, frontend build and lint clean.

### Signalling end-to-end without a GPU

```bash
scripts/dev_local.sh &     # or start the two test-double workers + backend manually
python tests/e2e/e2e_client.py --base-url http://127.0.0.1:8000 --users 2
python tests/e2e/e2e_client.py --base-url http://127.0.0.1:8000 --users 3 --checks connect   # queueing
```

Result of the last local run: two parallel users each connected through the
backend's signalling proxy to their own fastrtc worker and received 25 fps
video with no frozen frames, plus audio. Data-channel context and interrupt
flows completed. A third user was queued and promoted when a slot freed. The
replies in this run were scripted by the test double; it does **not** test the
AI, voice or avatar.

## Staged acceptance on the GPU server

Do not move to the next stage while a stage fails.

**Stage 2: official OpenAvatarChat works alone.**
`cd vendor/OpenAvatarChat && bash run_docker_cuda128.sh --config config/chat_with_openai_compatible_bailian_cosyvoice_flashhead.yaml`
needs a DashScope key and is only a smoke test. Alternatively run our worker image
directly and open `https://<server>:8282/ui/index.html` through an SSH tunnel.

**Stage 4–5: our pipeline.** Run `scripts/start.sh`, then:

```bash
python tests/e2e/e2e_client.py --base-url https://$APP_DOMAIN --checks connect,context,interrupt
nvidia-smi --query-gpu=memory.used,utilization.gpu --format=csv -l 1 > gpu.csv   # during the run
```

Record the numbers in [PERFORMANCE.md](PERFORMANCE.md).

**Speech path (VAD + ASR):** record a question as a WAV (16–48 kHz mono, a second of
silence at the end) and run
`python tests/e2e/e2e_client.py --base-url https://$APP_DOMAIN --checks speech --speech-wav question.wav`.

**Two users (Stage 7):** `--users 2` with two workers configured.

## Manual test checklist (browser)

Use Chrome or Edge on a desktop with a headset first, then speakers.

| # | Test | Steps | Pass criteria |
|---|---|---|---|
| 1 | Start conversation | Sign in → Start conversation → allow microphone | State goes Connecting → Connected/Listening only after the avatar video appears; video is the live avatar (idle motion), not a still image |
| 2 | Speech recognition | Say "Hello, can you hear me?" | Your words appear in the transcript; state goes Processing |
| 3 | AI response | Ask an open question | The answer is relevant and from the configured model (check `llm_first_token` in Monitoring) |
| 4 | Voice | Listen | The MiniMax voice is consistent across turns |
| 5 | Lip sync | Watch mouth vs. audio | Mouth movement matches syllables; no visible offset (the A/V buffer offset in the side panel stays well below 100 ms) |
| 6 | Context | "My name is John." … "What is my name?" | Answer contains "John" |
| 7 | Interruption | Ask "Explain how the system works in detail", then while it speaks say "Wait, I have another question. What time zone is London in?" | Avatar stops within ~1 s, the transcript marks the answer *interrupted*, the new question is answered, no old speech resumes. Repeat with the Interrupt button, and by interrupting early (while Generating response). |
| 8 | Two users | Two browsers / two accounts at once | Both get their own avatar if 2 workers are configured; otherwise the second sees a queue position and is connected when the first ends. Transcripts are separate. |
| 9 | Network failure | During a conversation disable Wi-Fi for 5 s, re-enable | State shows Reconnecting, then Listening; context retained ("What did I tell you my name was?"). Disable for >45 s: session ends cleanly with a message and the slot is freed (Monitoring). |
| 10 | Security | Open DevTools → Network/Sources: search for the MiniMax key and TURN secret. As user B call `GET /api/sessions/<A's id>` | Secrets not present anywhere; request returns 404 |

Also check: microphone permission denied shows a clear message; starting a
second tab shows "already have an active conversation" with the option to move
it; stopping the worker (`docker stop live-avatar-oac-worker-1-1`) makes new
sessions queue and Monitoring shows the worker down.
