"""A stand-in OpenTelemetry endpoint. It reads each request with OpenTelemetry's own schema, so a wrong field fails."""
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from google.protobuf.json_format import Parse
from opentelemetry.proto.collector.logs.v1.logs_service_pb2 import ExportLogsServiceRequest


def _plain(value):
    kind = value.WhichOneof("value")
    if kind == "array_value":
        return [_plain(v) for v in value.array_value.values]
    if kind == "kvlist_value":
        return _pairs(value.kvlist_value.values)
    return getattr(value, kind)


def _pairs(attributes) -> dict:
    return {a.key: _plain(a.value) for a in attributes}


class _Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        server = self.server
        server.requests.append({"path": self.path, "headers": self.headers})
        for resource in Parse(body, ExportLogsServiceRequest()).resource_logs:
            for scope in resource.scope_logs:
                server.records += [{"service": _pairs(resource.resource.attributes)["service.name"], "ns": r.time_unix_nano,
                                    "severity": r.severity_number, "body": _plain(r.body), **_pairs(r.attributes)}
                                   for r in scope.log_records]
        self.send_response(server.status)
        for name, value in server.reply_headers.items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(server.reply)))
        self.end_headers()
        self.wfile.write(server.reply)

    def log_message(self, *args):
        pass


class OtlpServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self):
        super().__init__(("127.0.0.1", 0), _Handler)
        self.requests, self.records = [], []
        self.status, self.reply, self.reply_headers = 200, b'{"partialSuccess":{}}', {}
        self.url = f"http://127.0.0.1:{self.server_address[1]}"
        threading.Thread(target=self.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()

    def close(self):
        self.shutdown()
        self.server_close()
