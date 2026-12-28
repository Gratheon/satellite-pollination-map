import json
import os
import re
import threading
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

from imagery import Busy, NotFound, get_image, get_scenes, keep_cache_small

HOST = os.environ.get("HOST", "")
PORT = int(os.environ.get("PORT", "9500"))
IMAGE_PATH = re.compile(r"/images/(\w+)/(\w+)\.png")


def parse_location(query):
    params = parse_qs(query)
    lat, lng = float(params["lat"][0]), float(params["lng"][0])
    if not (-80 <= lat <= 80 and -180 <= lng <= 180):
        raise ValueError("Location is out of range")
    return lat, lng


class ProxyHandler(BaseHTTPRequestHandler):
    timeout = 30

    def respond(self, status, content_type, body, max_age=0):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header(
            "Cache-Control", f"public, max-age={max_age}" if max_age else "no-store"
        )
        self.end_headers()
        self.wfile.write(body)

    def respond_error(self, status, message):
        self.respond(status, "application/json", json.dumps({"error": message}).encode())

    def do_GET(self):
        url = urlsplit(self.path)
        if url.path == "/health":
            return self.respond(200, "text/plain", b"ok")
        image = IMAGE_PATH.fullmatch(url.path)
        if url.path != "/scenes" and not image:
            return self.respond_error(404, "Not found")
        try:
            lat, lng = parse_location(url.query)
        except (KeyError, ValueError):
            return self.respond_error(400, "Valid lat and lng are required")
        try:
            if image:
                content = get_image(*image.groups(), lat, lng)
            else:
                content = get_scenes(lat, lng)
        except NotFound:
            return self.respond_error(404, "Not found")
        except Busy:
            return self.respond_error(503, "Too many requests, try again later")
        except HTTPError as error:
            status = 404 if error.code == 404 else 502
            return self.respond_error(status, "Satellite catalog request failed")
        except Exception:
            print(re.sub(r"\?\S+", "?...", traceback.format_exc()), flush=True)
            return self.respond_error(502, "Satellite data is unavailable")
        if image:
            return self.respond(200, "image/png", content, 30 * 24 * 3600)
        return self.respond(200, "application/json", content, 3600)


if __name__ == "__main__":
    threading.Thread(target=keep_cache_small, daemon=True).start()
    print(f"Satellite proxy on port {PORT}", flush=True)
    ThreadingHTTPServer((HOST, PORT), ProxyHandler).serve_forever()
