import queue
import threading
from db import update_task

_jobs = {}
_task_queue = queue.Queue()


def task_worker():
    while True:
        job_id = _task_queue.get()
        job = _jobs.get(job_id)
        if not job:
            _task_queue.task_done()
            continue
        update_task(job_id, status="running")
        job["status"] = "running"
        job["queue"].put({"type": "log", "level": "info", "msg": "任务已开始处理"})
        try:
            from services.extraction import run_extraction
            run_extraction(job_id, job["config"])
        finally:
            _task_queue.task_done()


def start_task_worker_once():
    if getattr(start_task_worker_once, "_started", False):
        return
    start_task_worker_once._started = True
    threading.Thread(target=task_worker, daemon=True).start()
