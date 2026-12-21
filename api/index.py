from urllib.parse import parse_qsl, urlencode

from app import app


class RestoreRewrittenPath:
    """Restore the browser path after Vercel rewrites requests to this function."""

    def __init__(self, application):
        self.application = application

    def __call__(self, environ, start_response):
        pairs = parse_qsl(environ.get("QUERY_STRING", ""), keep_blank_values=True)
        original_path = next((value for key, value in pairs if key == "__vercel_path"), None)
        if original_path is not None:
            environ["PATH_INFO"] = "/" + original_path.lstrip("/")
            environ["QUERY_STRING"] = urlencode(
                [(key, value) for key, value in pairs if key != "__vercel_path"],
                doseq=True,
            )
        return self.application(environ, start_response)


app.wsgi_app = RestoreRewrittenPath(app.wsgi_app)
