import os
import re
import sys
import glob
import subprocess


def cookies_txt_to_str(cookie_path):
    pairs = []
    for l in open(cookie_path, encoding="utf-8", errors="ignore"):
        if l.startswith("#") or not l.strip():
            continue
        p = l.rstrip("\n").split("\t")
        if len(p) >= 7 and "douyin" in p[0]:
            pairs.append(p[5] + "=" + p[6])
    return "; ".join(pairs)


def make_f2_config(cookie_path, out_dir):
    import yaml
    cookie = cookies_txt_to_str(cookie_path)
    conf = {"douyin": {
        "cookie": cookie, "mode": "one", "path": out_dir,
        "music": False, "cover": False, "desc": False, "folderize": False,
        "naming": "{aweme_id}", "interval": "all", "languages": "zh_CN", "lyric": False,
        "timeout": 30, "max_retries": 2, "max_connections": 3, "max_tasks": 2,
        "max_counts": 0, "page_counts": 20,
    }}
    cfg = os.path.join(out_dir, "_f2conf.yaml")
    with open(cfg, "w", encoding="utf-8") as f:
        yaml.safe_dump(conf, f, allow_unicode=True)
    return cfg


def download_douyin(url, out_dir, cfg_path):
    m = re.search(r"/video/(\d+)", url)
    aid = m.group(1) if m else None
    if not aid:
        return None
    found = glob.glob(os.path.join(out_dir, "**", f"{aid}*.mp4"), recursive=True)
    if found:
        return found[0]
    try:
        subprocess.run([sys.executable, "-m", "f2", "dy", "-c", cfg_path, "-u", url],
                       capture_output=True, timeout=180)
    except Exception:
        return None
    found = glob.glob(os.path.join(out_dir, "**", f"{aid}*.mp4"), recursive=True)
    return found[0] if found else None
