import threading
import uvicorn
import webview
import secrets

def _reserve_listener(default=8000, tries=20):
    """Keep the listening socket open until Uvicorn adopts it (no port race)."""
    import os, socket
    env = os.environ.get("AEVE_PORT")
    ports = [int(env)] if env else range(default, default + tries)
    for port in ports:
        sk = socket.socket()
        try:
            sk.bind(("127.0.0.1", port))
            sk.listen(128)
            return sk, sk.getsockname()[1]
        except OSError:
            sk.close()
            continue
    raise RuntimeError("no free port available for the Aeve server")


_LISTENER, _PORT = _reserve_listener()
import os as _os
_os.environ["AEVE_PORT"] = str(_PORT)
_LAUNCH_NONCE = secrets.token_urlsafe(32)
_os.environ["AEVE_LAUNCH_NONCE"] = _LAUNCH_NONCE
SERVER_URL = f"http://127.0.0.1:{_PORT}/?k={_LAUNCH_NONCE}"

import time
import urllib.request
from aeve_server import app

_SERVER_ERROR = []


def start_server():
    try:
        from aeve_server import start_bundled_ollama
        start_bundled_ollama()
        server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=_PORT))
        server.run(sockets=[_LISTENER])
    except BaseException as e:
        _SERVER_ERROR.append(e)

class DesktopApi:
    def __init__(self):
        self._maximized = False   # our view of the native maximize state

    def minimize(self):
        if len(webview.windows) > 0:
            webview.windows[0].minimize()

    # Maximize / restore via the NATIVE window state. WinForms maximizes on the
    # monitor the window is currently on and respects that monitor's work area —
    # which is exactly what a computed rect got wrong (it used the PRIMARY
    # screen, so on a second display the window jumped to the primary one). It's
    # instant, no transition, and has a proper restore.
    def maximize(self):
        if not webview.windows:
            return
        win = webview.windows[0]
        try:
            if self._maximized:
                win.restore()
                self._maximized = False
            else:
                win.maximize()
                self._maximized = True
        except Exception:
            try:
                win.toggle_fullscreen()          # last-resort fallback
            except Exception:
                pass

    # --- manual resize (the frameless window has no OS resize border) --------
    # The frontend draws thin drag handles on the window edges/corners; on drag
    # it reads the current bounds and pushes new ones. All logical pixels, which
    # is what the browser's screenX deltas are in too, so they map 1:1.
    def get_bounds(self):
        if not webview.windows:
            return None
        w = webview.windows[0]
        try:
            return {"x": int(w.x), "y": int(w.y),
                    "width": int(w.width), "height": int(w.height)}
        except Exception:
            return None

    def set_bounds(self, x, y, width, height):
        if not webview.windows:
            return
        w = webview.windows[0]
        try:
            if self._maximized:                   # leave the maximized state first
                try:
                    w.restore()
                except Exception:
                    pass
                self._maximized = False
            width = max(int(width), 960)          # matches create_window min_size
            height = max(int(height), 620)
            w.move(int(x), int(y))
            # Pure moves (window dragging) skip the resize: resizing to the
            # same size every frame makes WinForms relayout the WebView and
            # the drag visibly stutters.
            try:
                same = int(w.width) == width and int(w.height) == height
            except Exception:
                same = False
            if not same:
                w.resize(width, height)
        except Exception:
            pass

    def close(self):
        if len(webview.windows) > 0:
            webview.windows[0].destroy()

    def browse_directory(self):
        if len(webview.windows) > 0:
            result = webview.windows[0].create_file_dialog(webview.FOLDER_DIALOG)
            if result and len(result) > 0:
                return result[0]
        return None

if __name__ == '__main__':
    # Start the FastAPI server in a background daemon thread
    t = threading.Thread(target=start_server, daemon=True)
    t.start()

    # Wait until the server is up
    ready = False
    for _ in range(40):
        try:
            # The readiness probe must not carry the nonce: it is only for the
            # WebView navigation that receives the API token.
            urllib.request.urlopen(f"http://127.0.0.1:{_PORT}/")
            ready = True
            break
        except Exception:
            if _SERVER_ERROR:
                break
            time.sleep(0.2)

    if not ready:
        detail = str(_SERVER_ERROR[0]) if _SERVER_ERROR else "server did not become ready"
        raise RuntimeError(f"Aeve server failed to start: {detail}")

    # Launch native desktop application window.
    # Frameless: the white Windows title bar clashed with the dark UI, so the
    # app draws its own mac-style header (traffic lights + drag region in the
    # topbar — see static/js/app.js). DesktopApi provides minimize/maximize/
    # close for those buttons.
    api = DesktopApi()
    window = webview.create_window(
        'Aeve', SERVER_URL, width=1280, height=800, min_size=(960, 620),
        frameless=True, easy_drag=False,
        background_color='#0a0c10', js_api=api)
    webview.start()
