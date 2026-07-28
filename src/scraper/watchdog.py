import logging
import os
import socket
import subprocess
import time


logging.basicConfig(level=logging.INFO, format="%(asctime)s - [watchdog] %(message)s")


def wait_for_port_release(host: str, port: int, timeout_seconds: int = 15) -> bool:
    deadline = time.time() + timeout_seconds
    while time.time() < deadline:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.settimeout(1)
            if sock.connect_ex((host, port)) != 0:
                return True
        time.sleep(1)
    return False


def run_server():
    current_dir = os.path.dirname(os.path.abspath(__file__))
    project_root = os.path.dirname(current_dir)
    server_dir = os.path.join(project_root, "server")
    command = [
        "python",
        "-m",
        "uvicorn",
        "main:app",
        "--host",
        "0.0.0.0",
        "--port",
        "8000",
    ]

    while True:
        if not wait_for_port_release("127.0.0.1", 8000):
            logging.error("Port 8000 is still occupied. Skip restart and retry in 10 seconds.")
            time.sleep(10)
            continue

        logging.info("Starting server in %s", server_dir)
        process = subprocess.Popen(command, cwd=server_dir)
        process.wait()

        logging.warning("Server exited with code %s", process.returncode)
        logging.info("Restarting in 5 seconds...")
        time.sleep(5)


if __name__ == "__main__":
    run_server()
