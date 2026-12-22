from urllib.parse import parse_qsl, urlencode

from app import app


class RestoreRewrittenPath:
    """Restore the browser path after Vercel rewrites requests to this function."""

    def __init__(self, application):
        self.application = application

    def __call__(self, environ, start_response):
        pairs = parse_qsl(environ.get("QUERY_STRING", ""), keep_blank_values=True)
        original_path = next((value for key, value in pairs if key == "fyyapik_path"), None)
        rewritten_path = environ.get("PATH_INFO", "")
        path_prefix = "/api/index/__path__"
        if original_path is None and rewritten_path.startswith(path_prefix):
            # Backend framework rewrites can drop destination query parameters.
            # Carry the requested route in the rewritten path as well, then
            # restore it before Flask's router matches any endpoint.
            original_path = rewritten_path[len(path_prefix):]
        if original_path is not None:
            environ["PATH_INFO"] = "/" + original_path.lstrip("/")
            environ["QUERY_STRING"] = urlencode(
                [(key, value) for key, value in pairs if key != "fyyapik_path"],
                doseq=True,
            )
        return self.application(environ, start_response)


app.wsgi_app = RestoreRewrittenPath(app.wsgi_app)
