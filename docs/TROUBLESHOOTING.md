# Troubleshooting

Logs: `docker compose --env-file .env -f deploy/docker-compose.yml logs -f <service>` (`backend`, `web`, `oac-worker-1`, `coturn`).

| Symptom | Likely cause | Fix |
|---|---|---|
| UI stays in "Waiting for a free avatar" | No healthy worker | `curl 127.0.0.1:8000/api/health/ready`. Check the worker log for model or CUDA errors; check `OAC_WORKERS` matches the started workers. |
| Worker exits with `api_key is required` / `needs LLM_API_KEY` | Missing key | Set `MINIMAX_API_KEY` in `.env`, then `up -d`. |
| Worker log: `CUDA out of memory` | Two workers on one GPU, or a Qwen server sharing it | Use one worker per GPU, the FlashHead `lite` model, or MuseTalk. |
| Worker log: flash-attn import error | GPU older than Ampere, or the build failed | Use MuseTalk, or rebuild the image on an Ampere+ GPU. |
| "Connecting" forever, then "could not establish the video connection" | ICE failure: UDP blocked, TURN misconfigured | Open 3478 tcp/udp and 49160–49360/udp in the cloud firewall; set `PUBLIC_IP`/`PRIVATE_IP`; check that `TURN_URLS` resolves to the server. Test at https://webrtc.github.io/samples/src/content/peerconnection/trickle-ice/ with credentials from `/api/rtc/ice-servers`. |
| `WORKER_BUSY` message | The previous connection is still closing on the worker | The client retries automatically for 20 s; persistent busy means a stuck connection: restart the worker. |
| Video shows but no voice | Browser autoplay, or TTS failure | Click on the page once; check the worker log for `MiniMax TTS error` (1004 = bad key, 1002/1039 = rate limit, 2013 = bad voice id or parameters). |
| The avatar answers its own voice | Speaker echo | Use a headset; keep echo cancellation on (the default). |
| The avatar cuts you off mid-sentence | VAD end delay too short | Increase `VAD_END_DELAY_SAMPLES` (16000 = 1 s). |
| Long delay before answers | Slow LLM reasoning | Keep `LLM_REASONING_EFFORT=low` and the M3.1-Flash model. Check *llm_first_token* in Monitoring. |
| Every answer is "Sorry, I'm having trouble answering right now…" and there is no voice; worker log shows `LLM API returned HTTP 402` and `MiniMax TTS error 1008: insufficient balance` | The MiniMax account has no credit | Top up the account on the MiniMax platform (billing page). The key itself is valid. No restart is needed. |
| "The AI model could not answer…" alert | MiniMax error (auth, rate limit, model retired) | The worker log shows the HTTP status. Check the `LLM_MODEL` name; M2 models are retired. |
| Lips out of sync | Wrong fps setting | The configs set `output_video_fps` to the avatar fps (25 FlashHead / 24 MuseTalk); keep them equal if you edit them. |
| Microphone permission error | Page not served over HTTPS, or permission denied | Use the HTTPS domain; reset site permissions in the browser. |
| Mic works but nothing is recognised | VAD thresholds, or a very quiet mic | Lower `VAD_VOLUME_THRESHOLD_DB` (e.g. -55) or `VAD_SPEAKING_THRESHOLD` (e.g. 0.2). |
| Backend refuses to start in production | Weak secrets | Set 32+ character `APP_SECRET_KEY` and `APP_INTERNAL_TOKEN`. |
| Caddy cannot get a certificate | DNS not pointing at the server, or port 80 closed | Fix DNS, open 80/tcp. |
