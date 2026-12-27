from fastapi import APIRouter, Depends, Request

from control_plane.admin import need_password, read_body
from gateway.errors import GatewayError
from gateway.prompts import MAX_VERSION, NAME, VARIABLE
from gateway.traces import clean

router = APIRouter(prefix="/api/prompts")

MAX_LETTERS = 10_000
# Our own code fills in these prompts, so a live version may use only these variables.
KNOWN_VARIABLES = {"refund-agent": set(), "refund-check": {"order"}}


def check_name(name: str) -> None:
    if not NAME.fullmatch(name):
        raise GatewayError(
            400, "A prompt name may hold small letters, numbers and dashes.", "invalid_name"
        )


@router.get("")
async def list_prompts(request: Request):
    rows = await request.app.state.db.fetch(
        "SELECT p.name, max(p.version) AS newest, count(*) AS versions, max(l.version) AS live"
        " FROM prompts p LEFT JOIN prompt_labels l ON l.name = p.name AND l.label = 'live'"
        " GROUP BY p.name ORDER BY p.name"
    )
    return {"prompts": [dict(row) for row in rows]}


@router.get("/{name}")
async def one_prompt(request: Request, name: str):
    check_name(name)
    rows = await request.app.state.db.fetch(
        "SELECT p.version, p.text, p.created_at, l.version IS NOT NULL AS live FROM prompts p"
        " LEFT JOIN prompt_labels l"
        " ON l.name = p.name AND l.version = p.version AND l.label = 'live'"
        " WHERE p.name = $1 ORDER BY p.version DESC",
        name,
    )
    if not rows:
        raise GatewayError(404, "There is no prompt with this name.", "not_found")
    versions = [
        {
            **dict(row),
            "created_at": row["created_at"].isoformat(),
            "variables": sorted(set(VARIABLE.findall(row["text"]))),
        }
        for row in rows
    ]
    return {"name": name, "versions": versions}


@router.post("/{name}/versions", dependencies=[Depends(need_password)])
async def save_version(request: Request, name: str):
    check_name(name)
    text = (await read_body(request)).get("text")
    if not isinstance(text, str) or not text.strip() or len(text) > MAX_LETTERS:
        raise GatewayError(
            400, f"'text' must have 1 to {MAX_LETTERS} letters.", "invalid_text"
        )
    async with request.app.state.db.acquire() as db, db.transaction():
        # Two saves at once would otherwise both choose the same number.
        await db.execute("SELECT pg_advisory_xact_lock(hashtext($1))", f"prompt {name}")
        version = await db.fetchval(
            "INSERT INTO prompts (name, version, text)"
            " SELECT $1::text, coalesce(max(version), 0) + 1, $2 FROM prompts WHERE name = $1"
            " RETURNING version",
            name, clean(text),
        )
    return {"name": name, "version": version}


@router.post("/{name}/promote", dependencies=[Depends(need_password)])
async def promote(request: Request, name: str):
    """Only moves the label. No version is changed."""
    check_name(name)
    version = (await read_body(request)).get("version")
    if type(version) is not int or not 1 <= version <= MAX_VERSION:
        raise GatewayError(400, "'version' must be a whole number.", "invalid_version")
    db = request.app.state.db
    text = await db.fetchval(
        "SELECT text FROM prompts WHERE name = $1 AND version = $2", name, version
    )
    if text is None:
        raise GatewayError(404, "There is no such prompt or version.", "not_found")
    unknown = set(VARIABLE.findall(text)) - KNOWN_VARIABLES.get(name, set())
    if name in KNOWN_VARIABLES and unknown:
        raise GatewayError(
            400, f"Nothing fills in these variables: {', '.join(sorted(unknown))}.",
            "unknown_variable",
        )
    await db.execute(
        "INSERT INTO prompt_labels (name, label, version) VALUES ($1, 'live', $2)"
        " ON CONFLICT (name, label) DO UPDATE SET version = $2, moved_at = now()",
        name, version,
    )
    return {"name": name, "live": version}
