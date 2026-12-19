import socket, threading, time
import uvicorn
import webview
from app.main import app

webview.settings["ALLOW_DOWNLOADS"] = True


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def main():
    port = free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    while not server.started:
        time.sleep(0.1)
    webview.create_window("Sample Finder", f"http://127.0.0.1:{port}", width=520, height=820)
    webview.start()
    server.should_exit = True


if __name__ == "__main__":
    main()
