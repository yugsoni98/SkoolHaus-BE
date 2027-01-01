"""The API description lists the refusals an operation can answer with (QA suite API-CON-03)."""

from fastapi import FastAPI


def test_every_operation_lists_its_refusals(app: FastAPI) -> None:
    schema = app.openapi()
    ops = [(p, m, o) for p, v in schema["paths"].items() for m, o in v.items()]
    assert ops
    for path, method, op in ops:
        assert {"404", "409"} <= set(op["responses"]), (method, path)
    guarded = op_of(schema, "/api/v1/academic/years", "post")
    assert {"401", "403", "422"} <= set(guarded["responses"])
    for path, method in (
        ("/api/v1/people/import", "post"),
        ("/api/v1/fees/reports/day-book", "get"),
        ("/api/v1/audit/events/export", "get"),
    ):
        assert "202" in op_of(schema, path, method)["responses"], path
    assert "202" not in op_of(schema, "/api/v1/academic/years", "post")["responses"]
    assert schema["components"]["schemas"]["ErrorBody"]["required"] == ["error"]


def op_of(schema: dict, path: str, method: str) -> dict:  # type: ignore[type-arg]
    return schema["paths"][path][method]
