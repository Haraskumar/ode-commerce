"""One Waitress worker per role, reachable only via its authenticated loopback edge."""
from concurrent.futures import ThreadPoolExecutor
import hmac
import os
import sys

from waitress import create_server, wasyncore


def protected(app, guard):
    def application(env, start_response):
        supplied = env.pop("HTTP_X_ODE_GUARD", "")
        if (env.get("REMOTE_ADDR") != "127.0.0.1" or not supplied.isascii()
                or not hmac.compare_digest(guard, supplied) or env.pop("HTTP_X_ODE_SCHEME", "") != "https"):
            start_response("403 Forbidden", [("Cache-Control","no-store"),("Content-Length","0")])
            return [b""]
        # Waitress removes untrusted Forwarded/X-Forwarded-* headers. Only the
        # secret-bearing edge may assert the external TLS scheme.
        env["wsgi.url_scheme"] = "https"
        return app(env, start_response)
    return application


def serve(app, port, guard, control=None):
    channels = {}
    server = create_server(protected(app, guard), map=channels, host="127.0.0.1", port=port,
                           threads=4, connection_limit=32, channel_timeout=12, cleanup_interval=1,
                           asyncore_loop_timeout=0.2, max_request_body_size=8192,
                           max_request_header_size=16384, clear_untrusted_proxy_headers=True,
                           expose_tracebacks=False)
    with ThreadPoolExecutor(max_workers=1) as loop:
        running = loop.submit(server.run)
        try:
            if control is None:
                print("ready",flush=True)
                sys.stdin.readline()
            else:
                control()
        finally:
            # Drain the edge first. Closing from the control thread can race
            # WinSock select() (10038). Wake the I/O loop to close its own map.
            server.task_dispatcher.shutdown(timeout=12)
            if not running.done():
                server.trigger.pull_trigger(lambda: wasyncore.close_all(map=channels))
            try:
                running.result(timeout=16)  # propagate worker loop failures
            finally:
                if running.done() and channels:
                    wasyncore.close_all(map=channels)


def rehearsal(app):
    from .rehearsal_wsgi import control
    serve(app, int(os.environ.pop("UPSTREAM_PORT")), os.environ.pop("EDGE_GUARD"), control)


if __name__ == "__main__":
    from .rehearsal_wsgi import application_factory
    rehearsal(application_factory())
