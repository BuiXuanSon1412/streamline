import json
import logging

from rest_framework import exceptions

from streamline.core.errors import exception_handler
from streamline.core.logging import JsonFormatter, request_id_var


def test_unknown_url_uses_the_error_shape(client):
    response = client.get("/nope")
    assert response.status_code == 404
    error = {"code": "not_found", "message": "Not found.", "details": {}}
    assert response.json() == {"error": error}


def test_validation_errors_put_fields_in_details():
    response = exception_handler(exceptions.ValidationError({"name": ["required"]}), {})
    assert response.data["error"]["code"] == "validation_error"
    assert response.data["error"]["details"] == {"name": ["required"]}


def test_api_errors_keep_their_code():
    response = exception_handler(exceptions.NotAuthenticated(), {})
    assert response.data["error"]["code"] == "not_authenticated"
    assert response.data["error"]["details"] == {}


def test_request_id_is_echoed_when_safe_and_replaced_when_not(client):
    def echoed(value):
        return client.get("/healthz", headers={"X-Request-ID": value})["X-Request-ID"]

    assert echoed("abc12345") == "abc12345"
    assert echoed("bad id!") != "bad id!"


def test_log_lines_are_json_with_the_request_id():
    record = logging.LogRecord("x", logging.INFO, __file__, 1, "hello %s", ("there",), None)
    token = request_id_var.set("req-12345678")
    try:
        data = json.loads(JsonFormatter().format(record))
    finally:
        request_id_var.reset(token)
    assert data["message"] == "hello there"
    assert data["request_id"] == "req-12345678"
    assert data["time"].endswith("+00:00")


def test_openapi_schema_is_served(client):
    response = client.get("/api/schema/")
    assert response.status_code == 200
