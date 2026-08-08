import os
import re
import sys
import glob
import subprocess


def cookies_txt_to_str(cookie_path):
    if not cookie_path or not os.path.exists(cookie_path):
        return ""
    pairs = []
    for l in open(cookie_path, encoding="utf-8", errors="ignore"):
        if l.startswith("#") or not l.strip():
            continue
        p = l.rstrip("\n").split("\t")
        if len(p) >= 7 and "douyin" in p[0]:
            pairs.append(p[5] + "=" + p[6])
    return "; ".join(pairs)


def _read_browser_cookie():
    """读取插件推送的 cookie 文件（优先级最高）"""
    p = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                     "data", "douyin_cookie.txt")
    if os.path.exists(p):
        with open(p, encoding="utf-8") as f:
            s = f.read().strip()
        if s:
            return s
    return None


def make_f2_config(cookie_path, out_dir):
    import yaml
    cookie = _read_browser_cookie() or cookies_txt_to_str(cookie_path)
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
    if aid:
        found = glob.glob(os.path.join(out_dir, "**", f"{aid}*.mp4"), recursive=True)
        if found:
            return found[0]
    before = {
        path: os.path.getmtime(path)
        for path in glob.glob(os.path.join(out_dir, "**", "*.mp4"), recursive=True)
    }
    try:
        env = {k: v for k, v in os.environ.items()
               if k.lower() not in ("http_proxy", "https_proxy", "all_proxy")}
        subprocess.run([sys.executable, "-m", "f2", "dy", "-c", cfg_path, "-u", url],
                       capture_output=True, timeout=180, env=env)
    except Exception:
        return None
    if aid:
        found = glob.glob(os.path.join(out_dir, "**", f"{aid}*.mp4"), recursive=True)
        return found[0] if found else None

    # v.douyin.com 等短分享链接中没有作品 ID。F2 会自行解析跳转，
    # 下载后用本次新增或更新的文件定位实际视频。
    candidates = []
    for path in glob.glob(os.path.join(out_dir, "**", "*.mp4"), recursive=True):
        mtime = os.path.getmtime(path)
        if path not in before or mtime > before[path]:
            candidates.append((mtime, path))
    return max(candidates)[1] if candidates else None
