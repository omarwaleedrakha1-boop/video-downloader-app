#!/usr/bin/env python3
"""End-to-end smoke test: posts links to a running instance, waits, pulls files.

Usage: python3 tests/smoke_test.py [base_url]
Prints one row per link: platform, status, size, or the failure reason.
"""
import json
import os
import sys
import time
import urllib.request

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000").rstrip("/")
OUT = os.environ.get("SMOKE_OUT", "/tmp/vd-files")

CASES = [
    ("generic mp4", "https://test-videos.co.uk/vids/bigbuckbunny/mp4/h264/360/Big_Buck_Bunny_360_10s_1MB.mp4", "video", "360"),
    ("soundcloud", "https://soundcloud.com/ethmusic/lostin-powers-she-so-heavy", "audio", ""),
    ("tiktok", "https://www.tiktok.com/@scout2015/video/6718335390845095173", "video", ""),
    ("dailymotion", "https://www.dailymotion.com/video/x5q9zr", "video", "360"),
    ("archive.org", "https://archive.org/details/BigBuckBunny_124", "video", "360"),
    ("youtube", "https://www.youtube.com/watch?v=aqz-KE-bpKQ", "video", "360"),
    ("vimeo", "https://vimeo.com/76979871", "video", ""),
]


def post(url, mode, quality):
    body = json.dumps({"url": url, "mode": mode, "quality": quality}).encode()
    req = urllib.request.Request(BASE + "/api/jobs", data=body,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as res:
        return json.load(res)


def poll(job_id, timeout):
    deadline = time.time() + timeout
    job = {}
    while time.time() < deadline:
        with urllib.request.urlopen(f"{BASE}/api/jobs/{job_id}", timeout=30) as res:
            job = json.load(res)
        if job["status"] in ("done", "error"):
            return job
        time.sleep(1)
    return job


def pull(job, dest):
    url = f"{BASE}/api/jobs/{job['id']}/file"
    with urllib.request.urlopen(url, timeout=180) as res:
        data = res.read()
        ctype = res.headers.get("Content-Type")
        disp = res.headers.get("Content-Disposition")
    with open(dest, "wb") as fh:
        fh.write(data)
    return len(data), ctype, disp


def main():
    os.makedirs(OUT, exist_ok=True)
    jobs = []
    for label, url, mode, quality in CASES:
        try:
            job = post(url, mode, quality)
            jobs.append((label, url, mode, job))
            print(f"queued {label}: {job['id']}", flush=True)
        except Exception as exc:
            print(f"POST failed {label}: {exc}", flush=True)
    results = []
    for label, url, mode, job in jobs:
        job = poll(job["id"], 300)
        row = {"label": label, "url": url, "mode": mode, "status": job["status"],
               "extractor": job.get("extractor"), "title": job.get("title"),
               "kind": job.get("kind"), "error": job.get("error"),
               "elapsed": job.get("elapsed")}
        if job["status"] == "done":
            dest = os.path.join(OUT, f"{label.replace(' ', '_')}_{job['filename']}")
            size, ctype, disp = pull(job, dest)
            row.update({"file": dest, "bytes": size, "content_type": ctype,
                        "content_disposition": disp})
        results.append(row)
    print(json.dumps(results, ensure_ascii=False, indent=2))
    with open("/tmp/vd-results.json", "w") as fh:
        json.dump(results, fh, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    main()
