# Deployment and GPU guide

## 1. Server

These are planning targets from the brief. Confirm them with the measurements in
[TESTING.md](TESTING.md) Stage 5.

| Item | Starting point |
|---|---|
| GPU | NVIDIA, ~24 GB VRAM (e.g. L4 / A10G / RTX 4090 / A5000). OpenAvatarChat's image is CUDA 12.8, so the **driver must be ≥ 570**. FlashHead needs `flash-attn` (Ampere or newer). |
| CPU / RAM / disk | 8 vCPU, 32 GB RAM, 100 GB SSD (the image is large; models take ~20–30 GB) |
| OS | Ubuntu 22.04 or 24.04 with the NVIDIA driver installed |
| Network | Public IPv4 and a DNS name pointing at it |

Open these ports in the cloud security group: 22/tcp, 80/tcp, 443/tcp, 3478/tcp+udp, 49160–49360/udp.

## 2. Install

```bash
git clone <this repo> live-avatar && cd live-avatar
scripts/gpu_host_setup.sh            # Docker, NVIDIA Container Toolkit, uv, git-lfs, ufw rules
# log out/in once so your user is in the docker group
cp .env.example .env
```

Edit `.env`:

| Setting | Value |
|---|---|
| `APP_DOMAIN`, `FRONTEND_ORIGINS`, `TURN_REALM`, `STUN_URLS`, `TURN_URLS` | Your DNS name |
| `APP_SECRET_KEY`, `APP_INTERNAL_TOKEN`, `TURN_SHARED_SECRET` | `openssl rand -hex 32` each |
| `PUBLIC_IP`, `PRIVATE_IP` | `curl -4 ifconfig.me` and `hostname -I` |
| `MINIMAX_API_KEY` | Your MiniMax key (used for both LLM and TTS unless `LLM_API_KEY` is set) |
| `ADMIN_EMAILS` | Accounts that may open Monitoring |
| `OAC_CONFIG_TEMPLATE` | FlashHead (default) or MuseTalk |

Put the approved avatar reference in `oac/resource/avatar/`: `avatar.png` for
FlashHead, `avatar.mp4` for MuseTalk. See the README in that folder for the
requirements.

```bash
scripts/build.sh      # 30–90 min the first time: OpenAvatarChat image, flash-attn build, models
```

## 3. Start, stop and update

```bash
scripts/start.sh                    # one avatar worker
scripts/start.sh --two-workers      # two workers (set OAC_WORKERS and MAX_CONCURRENT_SESSIONS=2 first)
docker compose --env-file .env -f deploy/docker-compose.yml ps
docker compose --env-file .env -f deploy/docker-compose.yml logs -f oac-worker-1 backend
scripts/stop.sh                     # stop (keeps database and certificates)
scripts/stop.sh --purge             # also delete volumes
```

After changing `.env` or `oac/` files: `docker compose ... up -d --build`.
Workers re-render their config from `.env` on every start.

## 4. Two simultaneous users

Each user needs their own worker process (`concurrent_limit: 1`). Options:

1. **Two GPUs:** set `WORKER1_GPU=0`, `WORKER2_GPU=1`.
2. **One GPU:** only if the measured peak VRAM of one worker, during speech, is below
   about 45% of the card. Measure it first (TESTING.md Stage 5) with
   `nvidia-smi --query-gpu=memory.used --format=csv -l 1`.

Then set:

```
OAC_WORKERS=worker-1=http://127.0.0.1:8282,worker-2=http://127.0.0.1:8283
MAX_CONCURRENT_SESSIONS=2
```

If the second worker fails to load (CUDA out of memory in its log) or video FPS
drops below the avatar fps with two active users, go back to one worker. Further
users will then see a queue position instead of a broken avatar.

## 5. Switching models

| Change | Settings |
|---|---|
| Local Qwen instead of MiniMax | Run vLLM (`vllm serve Qwen/Qwen3-8B --port 8001 --gpu-memory-utilization 0.25`), then `LLM_PROVIDER=qwen`, `LLM_API_URL=http://127.0.0.1:8001/v1`, `LLM_MODEL=Qwen/Qwen3-8B`. VRAM is shared with the avatar; measure. |
| Faster or better MiniMax text model | `LLM_MODEL=MiniMax-M4` (slower, stronger) or `MiniMax-M3.1-Flash` (default). Keep `LLM_REASONING_EFFORT=low` for conversation. |
| SenseVoice instead of Whisper | `ASR_WHISPER_ENABLED=False`, `ASR_SENSEVOICE_ENABLED=True` |
| MuseTalk | `OAC_CONFIG_TEMPLATE=/opt/app-oac/config/avatar_musetalk_duplex.tmpl.yaml`, `avatar.mp4` |
| Voice | `MINIMAX_TTS_VOICE_ID` (MiniMax system voice list, or a cloned voice id you are licensed to use) |

## 6. Backups

The SQLite database is in the `live-avatar_backend-data` volume:
`docker run --rm -v live-avatar_backend-data:/d -v $PWD:/b alpine cp /d/app.db /b/app.db.bak`
