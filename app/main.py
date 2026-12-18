import json

from fastapi import FastAPI, Request

from app import policy, store
from app.tools import TOOLS

app = FastAPI()


@app.get("/tools")
def list_tools():
    listing = []
    for name, tool in TOOLS.items():
        listing.append(
            {
                "name": name,
                "description": tool["description"],
                "parameters": tool["parameters"],
            }
        )
    return listing


# Body schema for the /docs page. The body itself is still parsed by hand in call_tool.
CALL_BODY_DOCS = {
    "requestBody": {
        "required": True,
        "content": {
            "application/json": {
                "schema": {
                    "type": "object",
                    "required": ["caller_id", "role", "args"],
                    "properties": {
                        "caller_id": {"type": "string"},
                        "role": {"type": "string", "enum": ["teen", "parent", "coach"]},
                        "args": {"type": "object"},
                    },
                },
                "example": {
                    "caller_id": "P001",
                    "role": "parent",
                    "args": {},
                },
            }
        },
    }
}


@app.post("/tools/{name}", openapi_extra=CALL_BODY_DOCS)
async def call_tool(name: str, request: Request):
    # The body is parsed by hand so that bad input gets our error format, not FastAPI's 422.
    try:
        data = run_tool(name, await request.body())
    except policy.ToolError as error:
        return {"ok": False, "error": {"code": error.code, "message": error.message}}
    return {"ok": True, "data": data}


def run_tool(name, raw_body):
    if name not in TOOLS:
        raise policy.not_found("Unknown tool. GET /tools lists the available tools.")

    try:
        body = json.loads(raw_body)
    except (ValueError, RecursionError):
        raise policy.invalid_request("The request body is not valid JSON.")
    if not isinstance(body, dict):
        raise policy.invalid_request("The request body must be a JSON object.")

    tool = TOOLS[name]
    role = body.get("role")
    caller_id = policy.identify(body.get("caller_id"), role)
    args = body.get("args")
    policy.check_args(args, tool["parameters"])
    return tool["function"](caller_id, role, args)


@app.post("/reset")
def reset():
    store.reset()
    return {"ok": True, "data": {}}
