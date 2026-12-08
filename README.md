# تحميل فيديو - a small self-hosted video downloader

A one-page web app: paste a link, pick video or mp3, the server downloads it with
`yt-dlp` and hands the file back. Python standard library only, no framework,
no build step. Light UI in Arabic (RTL), navy accents.

```
video-downloader/
  app.py                 the server (stdlib http.server + yt-dlp subprocess)
  static/index.html      the page
  static/style.css       styling
  static/app.js          progress polling
  tests/smoke_test.py    posts real links to a running instance, pulls the files
  tests/shots.js         headless-Chrome screenshots of each UI state
  Dockerfile             for hosting (installs ffmpeg + yt-dlp)
  requirements.txt       yt-dlp + curl_cffi
  docs/                  screenshots from a real run
```

## Run it

```bash
python3 -m pip install -r requirements.txt     # yt-dlp + curl_cffi
# ffmpeg must be on PATH for merging and for mp3
ACCESS_PASSPHRASE='pick-something-long' python3 app.py    # http://localhost:8000
```

The app refuses to start without `ACCESS_PASSPHRASE` (12+ characters), so an
instance can never come up open by accident.

## How it works

- `POST /api/jobs {url, mode: video|audio, quality: ""|1080|720|480|360}` starts a job.
- A worker first reads metadata (`yt-dlp -J`) so the page can show the real title
  and fail fast on bad links, then downloads into `downloads/<job id>/`.
- The page polls `GET /api/jobs/<id>` for stage, percent, speed and ETA, then
  links `GET /api/jobs/<id>/file`, which streams the file as an attachment.
- Guards: a fixed platform allowlist, a 120 MB size cap, one job at a time,
  files deleted after 30 minutes, a disk-space check before each job, request
  bodies capped, and a passphrase gate on everything but `/healthz`.

## Security boundary

Three layers, because a URL check on the submitted link is not a boundary:

1. **Platform allowlist.** Only `instagram.com`, `x.com`/`twitter.com`,
   `facebook.com`/`fb.watch`, `tiktok.com`, `dailymotion.com`/`dai.ly`,
   `soundcloud.com`/`snd.sc` and `archive.org` (and their subdomains) are
   accepted; anything else is rejected before a job exists. Direct file links
   and YouTube are no longer accepted. yt-dlp is also started with
   `--use-extractors` limited to those seven, and the extractor that answers the
   metadata read is checked again, so a redirect or a page that resolves to a
   different extractor fails the job.
2. **Destination guard for the whole job.** `netguard.py` is installed into the
   yt-dlp child process through `sitecustomize.py`. It patches
   `socket.getaddrinfo` and `socket.socket.connect` so every destination is
   checked against `ipaddress.is_global` at resolution time and again at connect
   time: private, loopback, link-local, CGNAT, reserved, multicast, unspecified
   and cloud metadata addresses (`169.254.169.254`, `169.254.170.2`,
   `100.100.100.200`) are refused. That covers the submitted page, every
   redirect hop, and every media or CDN fetch yt-dlp makes, because they all end
   in a socket connect inside that process. DNS rebinding does not help, since
   the address actually dialled is the one checked. `--downloader native` keeps
   ffmpeg as a local muxer only, never a fetcher. The app proves the guard is
   live in a child process at startup and refuses to boot if it is not.
3. **Access gate.** Everything except `/healthz` needs a passphrase; a correct
   one sets an HMAC-signed, HttpOnly cookie for 30 days. Five wrong attempts per
   IP per five minutes, then a 429. `/api/*` answers 401 without the cookie, and
   job creation is capped per IP per hour (`JOBS_PER_HOUR`, default 20).

No account cookies, tokens or API keys are stored or passed to yt-dlp. There is
no option to load a cookies file any more.

Env vars: `ACCESS_PASSPHRASE` (required), `PORT`, `HOST`, `DOWNLOAD_DIR`,
`MAX_FILESIZE_MB`, `MAX_CONCURRENT_JOBS`, `JOB_TTL_SECONDS`, `META_TIMEOUT`,
`DOWNLOAD_TIMEOUT`, `JOBS_PER_HOUR`, `AUTH_TTL_SECONDS`, `YTDLP_PATH`,
`YTDLP_IMPERSONATE`.
`GET /api/health` reports yt-dlp version, ffmpeg, cookies and impersonation
state; `GET /healthz` is a plain `ok` for host health checks and costs nothing.
`render.yaml` is a Render Blueprint with the free-plan settings already in it.

## Deploy on Render (free plan)

Sized for 0.1 CPU / 512 MB RAM / no persistent disk:

| Setting | Value | Why |
| --- | --- | --- |
| `MAX_CONCURRENT_JOBS` | `1` | one ffmpeg merge at a time fits in 512 MB |
| `MAX_FILESIZE_MB` | `120` | file plus merge scratch stays well inside a small disk |
| `JOB_TTL_SECONDS` | `1800` | finished files leave the disk after 30 minutes |
| `DOWNLOAD_DIR` | `/data` | ephemeral, wiped on restart (fine, files are transient) |
| health check | `/healthz` | answers in milliseconds, no subprocess |

Steps: push this folder to a Git repo, then in Render choose **New > Blueprint**
and pick the repo (it reads `render.yaml`), or **New > Web Service** with runtime
Docker and `./Dockerfile`. Region: Frankfurt is the closest to Egypt. No card
needed for the free plan.

The app binds to `$PORT` and starts listening in well under a second; browser
impersonation is resolved on the first download instead of at boot, so a cold
start after the 15-minute sleep is just container start plus pip-installed
deps (already baked into the image).

What to expect on that footprint: the first request after a sleep waits for the
container (~10 to 20 s), 0.1 CPU makes ffmpeg merges slow (a 67 MB 480p file
took ~20 s to merge here on a full core; budget a minute or two), 750 instance
hours a month, and outbound bandwidth counts against the workspace allowance.


## What actually worked (tested 8 Dec 2026, from a datacenter IP in us-west-2)

yt-dlp 2026.10.21, ffmpeg 8.1.3, curl_cffi 0.13.0, impersonation target Chrome-136.

| Link | Result | File |
| --- | --- | --- |
| archive.org item (360p) | done | 61.9 MB mp4, h264 640x360 + aac, 9:56 |
| dailymotion video (best) | done | 125.2 MB mp4, h264 512x288 + aac, 10:05 |
| dailymotion video (audio mode) | done | 16.9 MB mp3 |
| tiktok video | done | 1.5 MB mp4, hevc 720x1280 + aac |
| X / Twitter video post | done | 9.3 MB mp4, h264 1280x720 + aac, 0:46 |
| X / Twitter post (audio mode) | done | 8.0 MB mp3, 5:41 |
| Facebook public video | done | 5.1 MB mp4, h264 1280x720 + aac, 1:14 |
| Facebook Reels clip | done | 3.3 s clip, mp4 |
| Instagram reel | done | 3.1 MB mp4, h264 720x1280 + aac, 0:13 |
| soundcloud track (audio mode) | done | 4.1 MB mp3, 2:23 |
| direct mp4 link | done before the allowlist existed; no longer accepted | 991 KB mp4 |
| YouTube | blocked | "Sign in to confirm you're not a bot" |
| Vimeo | blocked | "web client only works when logged-in" |
| Bilibili | blocked | HTTP 412 from this IP |

Everything that downloaded was checked with `ffprobe`: real container, real
codecs, real duration.

Those runs used a 300 MB cap. The shipped defaults are now 120 MB and one job
at a time, to fit Render's free instance, so the 125 MB dailymotion "best"
row would hit the cap today and the page would say so. 720p is the default
quality for the same reason.

### Where a login is required

These are login walls, not blocks: the same platform works for other public posts.

- **X / Twitter**: public video posts download without an account. Sensitive
  (NSFW) media and protected accounts raise "requires authentication" from the
  extractor, and those need a cookies file.
- **Facebook**: public videos and Reels download. Some videos answer "This video
  is only available for registered users"; those need cookies. A few old
  `/videos/vb.…` URLs no longer parse because Facebook dropped that page format.
- **Instagram**: public posts and reels download. Some posts return "Instagram
  sent an empty media response", which means that post needs a logged-in session.

### YouTube

This is the honest part. From a cloud/datacenter IP, YouTube answers every
player client with a bot check. Tested `default`, `android_vr`, `tv` and `ios`:
all four returned *Sign in to confirm you're not a bot*. It is not a bug in the
app and not fixable by picking a different client. Three real options:

1. **Cookies file** from a logged-in browser (`YTDLP_COOKIES_FILE=cookies.txt`).
   Works, but cookies expire every few weeks, and using a personal account this
   way can get it flagged.
2. **Residential proxy** (paid, usually per GB). Works, costs money, adds a
   dependency that breaks.
3. **Run it at home** on a Raspberry Pi or an old laptop on a normal home
   connection. Residential IP, so YouTube behaves. Needs a free Cloudflare
   Tunnel to expose it without port forwarding. Best option for YouTube, worst
   for "always on".

Also worth knowing: YouTube's terms do not allow downloading. A public site
that does it can attract takedowns and abuse. Fine as a personal tool, risky as
a public service.

## Hosting: what it would need

The app is one Python process plus `ffmpeg`; the Dockerfile is ready.

| Host | Free? | Reality |
| --- | --- | --- |
| Render (free web service) | yes | 0.1 CPU / 512 MB RAM, sleeps after 15 min idle, ephemeral disk, 750 instance hours/month, bandwidth allowance. Settings and steps below; no card needed to start. |
| Hugging Face Spaces | not for Docker anymore | CPU Basic is 2 vCPU / 16 GB free, but the docs now say Docker and Gradio Spaces need a paid plan (PRO); free accounts get 2 Gradio Spaces on ZeroGPU. Ephemeral 50 GB disk. |
| Koyeb | small free instance | Pricing page shows a free instance around 0.25 vCPU / 1 GB RAM / 1 GB storage with scale-to-zero. Confirm the current allowance at signup. |
| Oracle Cloud Always Free | yes, with a card | Real always-on ARM VM (Ampere A1), phone + card verification at signup, and "out of host capacity" is common in popular regions. The most capable free option, and the most fiddly. |
| Railway / Fly.io | no real free tier | Trial credit or pay-as-you-go; a small instance is roughly $5/month. |
| His own machine + Cloudflare Tunnel | free | Residential IP, so YouTube works. Needs a machine on 24/7. |

Whichever host, two limits matter: **disk** (files are transient, so a 1 GB disk
means `MAX_FILESIZE_MB` around 200 to 400) and **egress** (a 300 MB video per
download eats bandwidth allowances fast).

Deployment would need his account on the chosen host and his OK. Nothing has
been deployed.

## Maintenance risk

yt-dlp ships a release every few weeks and platforms change their players
constantly. Concrete examples from today's test run:

- TikTok only answered once `curl_cffi` was installed, so requests carry a
  browser TLS fingerprint. Without it: "Unexpected response from webpage request".
- Vimeo now demands a logged-in session for its web client.
- Bilibili returns 412 to datacenter IPs.
- `curl_cffi` 0.17 is rejected by yt-dlp 2026.10.21 ("Only curl_cffi versions
  0.5.10 and 0.10.x through 0.16.x are supported"), so the pin in
  `requirements.txt` matters. 0.17 silently disabled impersonation and
  Dailymotion broke with "No video formats found".

Plan on updating yt-dlp monthly, and expect one or two platforms to be broken at
any given time.

## Screenshots

`docs/phone-idle.png`, `docs/phone-progress.png`, `docs/phone-done.png`,
`docs/phone-error-youtube.png`, `docs/desktop-idle.png` - all rendered from a
real run against the local server, not mockups.
