import os
from flask import Flask
from config import APP_SECRET
from db import init_db
from task_queue import start_task_worker_once
from routes import register_routes

app = Flask(__name__)
app.secret_key = APP_SECRET

register_routes(app)

if __name__ == "__main__":
    init_db()
    start_task_worker_once()
    host = os.getenv("APP_HOST", "127.0.0.1")
    port = int(os.getenv("APP_PORT", "5678"))
    print(f"启动服务: http://{host}:{port}")
    app.run(debug=False, host=host, port=port, threaded=True)
