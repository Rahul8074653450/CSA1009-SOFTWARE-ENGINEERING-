
import threading
import time

import webview
from app import app


def run_flask():
    app.run(
        host="127.0.0.1",
        port=5000,
        debug=False,
        use_reloader=False
    )


if __name__ == "__main__":

    # Start the Flask backend
    server_thread = threading.Thread(
        target=run_flask,
        daemon=True
    )

    server_thread.start()

    # Give the local server time to start
    time.sleep(1)

    # Open the application in a separate desktop window
    webview.create_window(
        title=(
            "ProctorSecure: AI-Driven Examination "
            "Surveillance and Integrity Management System"
        ),
        url="http://127.0.0.1:5000/",
        width=1400,
        height=850,
        min_size=(1000, 650),
        resizable=True
    )

    webview.start()

