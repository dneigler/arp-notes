"""K§14 note_time: an optional 'HH:MM' wall clock beside note_date (pt-643od.884.135)."""

from __future__ import annotations

from typing import Any

import psycopg
import pytest
from app_ref import Ref, fails, ok
from arp_notes import mcp, repo, schema, sync
from arp_notes.config import HostConfig
from arp_notes.models import NoteCreate, NotePatch, NoteUpsert
from arp_notes.testing.fakedb import FakeDb
from pydantic import ValidationError
from repo_support import USER, add_note, upsert_body

pytestmark = pytest.mark.usefixtures("signed_urls")

GOOD = ["00:00", "04:05", "09:30", "16:00", "19:59", "23:59"]
# '16:0', '4:00 PM', '24:00', '16:00:00' and '' are the contract's own examples; the rest are the
# near misses a loose pattern lets through.
BAD = [
    "16:0",
    "4:00 PM",
    "24:00",
    "16:00:00",
    "",
    "25:99",
    "12:60",
    "1600",
    "16.00",
    " 16:00",
    "16:00 ",
    "16:00\n",
    "٠٦:٣٠",  # Arabic-Indic digits
]


def new_note(ref: Ref, title: str = "Class", **body: Any) -> dict[str, Any]:
    return ok(ref.post("/notes", json={"title": title, **body}), "Note", 201)


def row(db: FakeDb, note_id: int) -> dict[str, Any]:
    return db.run("SELECT * FROM notes WHERE id = %s", [note_id])[0]


def call(cfg: HostConfig, name: str, **args: Any) -> dict[str, Any]:
    tool = next(t for t in mcp.TOOLS if t.name == name)
    out = tool.handler(cfg, USER, **args)
    assert isinstance(out, dict)
    return out


# --- the column ---------------------------------------------------------------------------


def test_003_adds_the_column_to_a_database_that_has_only_001_and_002(fakedb: FakeDb) -> None:
    fakedb.run(schema.ddl())
    names = [name for name, _ in schema.migrations()]
    assert names == ["002_note_links_lane.sql", "003_note_time.sql"]
    migrations = dict(schema.migrations())
    fakedb.run(migrations["002_note_links_lane.sql"])
    for _ in range(2):  # runs twice without error
        fakedb.run(migrations["003_note_time.sql"])
    cols = {
        r["column_name"]: r
        for r in fakedb.run(
            "SELECT column_name, is_nullable, data_type FROM information_schema.columns"
            " WHERE table_name = 'notes'"
        )
    }
    assert (cols["note_time"]["is_nullable"], cols["note_time"]["data_type"]) == ("YES", "text")


def test_a_row_inserted_without_the_column_answers_null(
    notes_cfg: HostConfig, notes_db: FakeDb
) -> None:
    note_id = add_note(notes_db, note_date="2026-12-05")
    assert repo.get_note(notes_cfg, USER, note_id).note_time is None


@pytest.mark.parametrize("value", ["25:99", "24:00", "16:0", "4:00 PM", ""])
def test_the_check_constraint_refuses_a_bad_value(notes_db: FakeDb, value: str) -> None:
    with pytest.raises(psycopg.errors.CheckViolation):
        add_note(notes_db, note_date="2026-12-05", note_time=value)


@pytest.mark.parametrize("value", GOOD)
def test_the_check_constraint_accepts_a_good_value(notes_db: FakeDb, value: str) -> None:
    note_id = add_note(notes_db, note_date="2026-12-05", note_time=value)
    assert row(notes_db, note_id)["note_time"] == value


# --- the one validator ----------------------------------------------------------------------


@pytest.mark.parametrize("value", GOOD)
def test_the_models_accept_exactly_hh_mm(value: str) -> None:
    assert NoteCreate(title="t", note_date="2026-12-05", note_time=value).note_time == value
    assert NotePatch(note_time=value).note_time == value
    assert upsert_body(note_time=value, note_date="2026-12-05").note_time == value


@pytest.mark.parametrize("value", BAD)
def test_the_models_refuse_everything_else(value: str) -> None:
    for build in (
        lambda: NoteCreate(title="t", note_date="2026-12-05", note_time=value),
        lambda: NotePatch(note_time=value),
        lambda: NoteUpsert.model_validate(upsert_body().model_dump() | {"note_time": value}),
    ):
        with pytest.raises(ValidationError, match="note_time"):
            build()


def test_null_is_valid_and_distinct_from_omitted() -> None:
    assert NotePatch(note_time=None).model_fields_set == {"note_time"}
    assert NotePatch().model_fields_set == set()


@pytest.mark.parametrize("value", BAD)
def test_rest_refuses_a_bad_time_with_422_and_writes_nothing(ref: Ref, value: str) -> None:
    before = ref.db.run("SELECT count(*) AS n FROM notes")[0]["n"]
    body = {"title": "Bad", "note_date": "2026-12-05", "note_time": value}
    assert ref.post("/notes", json=body).status_code == 422
    assert ref.db.run("SELECT count(*) AS n FROM notes")[0]["n"] == before

    note = new_note(ref, note_date="2026-12-05", note_time="16:00")
    assert ref.patch(f"/notes/{note['id']}", json={"note_time": value}).status_code == 422
    assert row(ref.db, note["id"])["note_time"] == "16:00"


# --- reads: GET, list summary, by-entity, export ---------------------------------------------


def test_a_time_comes_back_from_every_read(ref: Ref) -> None:
    made = new_note(ref, note_date="2026-12-05", note_time="16:00", kind="masterclass")
    assert (made["note_date"], made["note_time"]) == ("2026-12-05", "16:00")

    got = ok(ref.get(f"/notes/{made['id']}"), "Note")
    assert got["note_time"] == "16:00"

    listed = ok(ref.get("/notes"), "NoteList")
    assert [i["note_time"] for i in listed["items"]] == ["16:00"]

    from repo_support import add_link

    add_link(ref.db, made["id"], "repertoire", 10)
    found = ok(ref.get("/notes/by-entity/repertoire/10"), "EntityNotes")
    assert found["items"][0]["note"]["note_time"] == "16:00"

    text = ref.get(f"/notes/{made['id']}/export").text
    assert 'note_time: "16:00"' in text.splitlines()


def test_a_note_without_a_time_answers_null_everywhere_and_exports_no_line(ref: Ref) -> None:
    made = new_note(ref, note_date="2026-12-05")
    assert "note_time" in made and made["note_time"] is None
    assert ok(ref.get(f"/notes/{made['id']}"), "Note")["note_time"] is None
    assert ok(ref.get("/notes"), "NoteList")["items"][0]["note_time"] is None
    assert "note_time" not in ref.get(f"/notes/{made['id']}/export").text


def test_export_writes_the_time_right_after_the_date(ref: Ref) -> None:
    made = new_note(ref, note_date="2026-12-05", note_time="09:05", place="Hall")
    head = ref.get(f"/notes/{made['id']}/export").text.split("\n---\n")[0].splitlines()
    keys = [line.split(":")[0] for line in head[1:]]
    assert keys.index("note_time") == keys.index("note_date") + 1
    assert keys.index("place") == keys.index("note_time") + 1


def test_the_list_order_ignores_the_time(ref: Ref) -> None:
    # Same day: the order is updated_at then id, newest first, so the later note comes first
    # whatever its time. A time-sorted list would put the 18:00 note first.
    late = new_note(ref, "Evening", note_date="2026-12-05", note_time="18:00")
    early = new_note(ref, "Morning", note_date="2026-12-05", note_time="09:00")
    items = ok(ref.get("/notes"), "NoteList")["items"]
    assert [i["id"] for i in items] == [early["id"], late["id"]]
    page = ok(ref.get("/notes", params={"limit": 1}), "NoteList")
    assert page["next_cursor"]
    second = ok(ref.get("/notes", params={"limit": 1, "before": page["next_cursor"]}))
    assert [i["id"] for i in second["items"]] == [late["id"]]


def test_date_filters_still_work_on_the_date_alone(ref: Ref) -> None:
    new_note(ref, "A", note_date="2026-12-05", note_time="23:59")
    new_note(ref, "B", note_date="2026-12-06", note_time="00:00")
    items = ok(ref.get("/notes", params={"date_from": "2026-12-05", "date_to": "2026-12-05"}))
    assert [i["title"] for i in items["items"]] == ["A"]


# --- the time needs a date -------------------------------------------------------------------


def test_create_with_a_time_and_no_date_is_422_and_writes_nothing(ref: Ref) -> None:
    fails(
        ref.post("/notes", json={"title": "x", "note_time": "16:00"}), 422, "note_time_needs_date"
    )
    assert ref.db.run("SELECT count(*) AS n FROM notes")[0]["n"] == 0


def test_patch_that_sets_a_time_on_a_dateless_note_is_422(ref: Ref) -> None:
    note = new_note(ref)
    response = ref.patch(f"/notes/{note['id']}", json={"note_time": "16:00"})
    fails(response, 422, "note_time_needs_date")
    assert row(ref.db, note["id"])["note_time"] is None
    assert row(ref.db, note["id"])["version"] == note["version"]  # nothing was written


def test_patch_may_set_the_date_and_the_time_together(ref: Ref) -> None:
    note = new_note(ref)
    patched = ok(
        ref.patch(f"/notes/{note['id']}", json={"note_date": "2026-12-05", "note_time": "16:00"}),
        "Note",
    )
    assert (patched["note_date"], patched["note_time"]) == ("2026-12-05", "16:00")


def test_patch_that_clears_the_date_clears_the_time(ref: Ref) -> None:
    note = new_note(ref, note_date="2026-12-05", note_time="16:00")
    patched = ok(ref.patch(f"/notes/{note['id']}", json={"note_date": None}), "Note")
    assert (patched["note_date"], patched["note_time"]) == (None, None)
    stored = row(ref.db, note["id"])
    assert (stored["note_date"], stored["note_time"]) == (None, None)


def test_patch_that_clears_the_date_but_names_a_time_is_422(ref: Ref) -> None:
    note = new_note(ref, note_date="2026-12-05", note_time="16:00")
    body = {"note_date": None, "note_time": "17:00"}
    fails(ref.patch(f"/notes/{note['id']}", json=body), 422, "note_time_needs_date")
    stored = row(ref.db, note["id"])
    assert (stored["note_date"], stored["note_time"]) == ("2026-12-05", "16:00")


def test_clearing_the_date_and_the_time_together_is_fine(ref: Ref) -> None:
    note = new_note(ref, note_date="2026-12-05", note_time="16:00")
    body = {"note_date": None, "note_time": None}
    patched = ok(ref.patch(f"/notes/{note['id']}", json=body), "Note")
    assert (patched["note_date"], patched["note_time"]) == (None, None)


def test_patch_null_clears_the_time_and_leaves_the_date(ref: Ref) -> None:
    note = new_note(ref, note_date="2026-12-05", note_time="16:00")
    patched = ok(ref.patch(f"/notes/{note['id']}", json={"note_time": None}), "Note")
    assert (patched["note_date"], patched["note_time"]) == ("2026-12-05", None)
    assert patched["version"] == note["version"] + 1  # an app note's version advances


def test_patch_changes_the_date_and_keeps_the_time(ref: Ref) -> None:
    note = new_note(ref, note_date="2026-12-05", note_time="16:00")
    patched = ok(ref.patch(f"/notes/{note['id']}", json={"note_date": "2026-12-06"}), "Note")
    assert (patched["note_date"], patched["note_time"]) == ("2026-12-06", "16:00")


def test_a_time_edit_does_not_touch_the_body(ref: Ref) -> None:
    note = new_note(ref, body_md="# Keep\n", note_date="2026-12-05")
    patched = ok(ref.patch(f"/notes/{note['id']}", json={"note_time": "10:15"}), "Note")
    assert patched["body_md"] == "# Keep\n" and patched["note_time"] == "10:15"


def test_an_imported_note_accepts_a_time_patch(ref: Ref) -> None:
    result = sync.upsert(ref.cfg, USER, upsert_body("d1", note_date="2026-10-18"))
    patched = ok(ref.patch(f"/notes/{result.note_id}", json={"note_time": "16:00"}), "Note")
    assert (patched["origin"], patched["note_time"]) == ("source", "16:00")
    assert patched["version"] == 1  # imports have no autosave version to advance
    cleared = ok(ref.patch(f"/notes/{result.note_id}", json={"note_time": None}), "Note")
    assert cleared["note_time"] is None and cleared["note_date"] == "2026-10-18"
    # Still read-only for the source's own fields.
    fails(ref.patch(f"/notes/{result.note_id}", json={"title": "x"}), 409, "read_only_import")


# --- sync upsert -------------------------------------------------------------------------------


def test_upsert_stores_the_time_with_the_date(notes_cfg: HostConfig, notes_db: FakeDb) -> None:
    result = sync.upsert(
        notes_cfg, USER, upsert_body("d1", note_date="2026-12-05", note_time="16:00")
    )
    assert result.outcome == "created"
    assert row(notes_db, result.note_id)["note_time"] == "16:00"
    assert repo.get_note(notes_cfg, USER, result.note_id).note_time == "16:00"


def test_upsert_without_a_time_keeps_it_and_one_with_a_time_sets_it(
    notes_cfg: HostConfig, notes_db: FakeDb
) -> None:
    first = sync.upsert(
        notes_cfg, USER, upsert_body("d1", note_date="2026-12-05", note_time="16:00")
    )
    note_id = first.note_id
    # The body changed and names no time: the stored 16:00 stays (the rule note_date has).
    again = sync.upsert(notes_cfg, USER, upsert_body("d1", "# Changed\n"))
    assert again.outcome == "updated"
    stored = row(notes_db, note_id)
    assert (stored["note_date"], stored["note_time"]) == ("2026-12-05", "16:00")
    # The body changed and names 17:30: it sets it.
    sync.upsert(notes_cfg, USER, upsert_body("d1", "# Changed twice\n", note_time="17:30"))
    assert row(notes_db, note_id)["note_time"] == "17:30"


@pytest.mark.parametrize("stored", [None, "16:00"], ids=["first_time", "correction"])
def test_a_same_hash_upsert_stores_the_time_it_names(
    notes_cfg: HostConfig, notes_db: FakeDb, stored: str | None
) -> None:
    first = sync.upsert(
        notes_cfg, USER, upsert_body("d1", note_date="2026-12-05", note_time=stored)
    )
    notes_db.run("UPDATE notes SET updated_at = '2026-01-01'")
    body = upsert_body("d1", note_time="17:30")
    result = sync.upsert(notes_cfg, USER, body)
    assert result.outcome == "unchanged"
    got = repo.get_note(notes_cfg, USER, first.note_id)
    assert (got.note_date, got.note_time) == ("2026-12-05", "17:30")
    moved = row(notes_db, first.note_id)["updated_at"]
    assert moved.year > 2026 or moved.month > 1
    # Sending it again writes nothing new.
    assert sync.upsert(notes_cfg, USER, body).outcome == "unchanged"
    assert row(notes_db, first.note_id)["updated_at"] == moved


@pytest.mark.parametrize("sent", [{}, {"note_time": None}], ids=["omitted", "null"])
def test_a_same_hash_upsert_without_a_time_keeps_it(
    notes_cfg: HostConfig, notes_db: FakeDb, sent: dict[str, Any]
) -> None:
    first = sync.upsert(
        notes_cfg, USER, upsert_body("d1", note_date="2026-12-05", note_time="16:00")
    )
    before = row(notes_db, first.note_id)["updated_at"]
    assert sync.upsert(notes_cfg, USER, upsert_body("d1", **sent)).outcome == "unchanged"
    stored = row(notes_db, first.note_id)
    assert (stored["note_date"], stored["note_time"]) == ("2026-12-05", "16:00")
    assert stored["updated_at"] == before


def test_a_same_hash_upsert_stores_the_date_that_comes_with_the_time(
    notes_cfg: HostConfig, notes_db: FakeDb
) -> None:
    first = sync.upsert(notes_cfg, USER, upsert_body("d1"))  # a note with no date
    with pytest.raises(repo.NoteTimeNeedsDate):
        sync.upsert(notes_cfg, USER, upsert_body("d1", note_time="16:00"))
    result = sync.upsert(
        notes_cfg, USER, upsert_body("d1", note_date="2026-12-05", note_time="16:00")
    )
    assert result.outcome == "unchanged"
    stored = row(notes_db, first.note_id)
    assert (stored["note_date"], stored["note_time"]) == ("2026-12-05", "16:00")


def test_upsert_with_a_time_and_no_date_anywhere_is_refused_and_writes_nothing(
    notes_cfg: HostConfig, notes_db: FakeDb
) -> None:
    with pytest.raises(repo.NoteTimeNeedsDate) as err:
        sync.upsert(notes_cfg, USER, upsert_body("d1", note_time="16:00"))
    assert (err.value.status, err.value.body) == (422, {"error": "note_time_needs_date"})
    assert notes_db.run("SELECT count(*) AS n FROM notes") == [{"n": 0}]

    sync.upsert(notes_cfg, USER, upsert_body("d2"))  # a note with no date
    with pytest.raises(repo.NoteTimeNeedsDate):
        sync.upsert(notes_cfg, USER, upsert_body("d2", "# Edited\n", note_time="16:00"))
    assert notes_db.run("SELECT note_time FROM notes") == [{"note_time": None}]


def test_upsert_may_name_a_time_for_a_note_whose_stored_date_covers_it(
    notes_cfg: HostConfig, notes_db: FakeDb
) -> None:
    sent = sync.upsert(notes_cfg, USER, upsert_body("d1", note_date="2026-12-05"))
    sync.upsert(notes_cfg, USER, upsert_body("d1", "# Edited\n", note_time="08:45"))
    stored = row(notes_db, sent.note_id)
    assert (stored["note_date"], stored["note_time"]) == ("2026-12-05", "08:45")


def test_upsert_over_rest_is_422_for_a_time_without_a_date(ref: Ref) -> None:
    body = upsert_body("d1", note_time="16:00").model_dump(mode="json", exclude_none=True)
    fails(ref.post("/notes/sync/upsert", json=body), 422, "note_time_needs_date")
    body["note_time"] = "4:00 PM"
    assert ref.post("/notes/sync/upsert", json=body).status_code == 422


# --- MCP ---------------------------------------------------------------------------------------


def test_mcp_create_then_get_agree(notes_cfg: HostConfig) -> None:
    made = call(
        notes_cfg, "create_note", title="Masterclass", note_date="2026-12-05", note_time="16:00"
    )
    assert made["note_time"] == "16:00"
    got = call(notes_cfg, "get_note", note_id=made["id"])
    assert (got["note_date"], got["note_time"]) == ("2026-12-05", "16:00")
    listed = call(notes_cfg, "list_notes")
    assert [i["note_time"] for i in listed["items"]] == ["16:00"]


def test_mcp_update_sets_and_empty_string_clears(notes_cfg: HostConfig) -> None:
    made = call(notes_cfg, "create_note", title="M", note_date="2026-12-05", note_time="16:00")
    changed = call(notes_cfg, "update_note", note_id=made["id"], note_time="17:30")
    assert changed["note_time"] == "17:30"
    cleared = call(notes_cfg, "update_note", note_id=made["id"], note_time="")
    assert (cleared["note_time"], cleared["note_date"]) == (None, "2026-12-05")


def test_mcp_a_bad_value_is_a_value_error_that_names_note_time(notes_cfg: HostConfig) -> None:
    with pytest.raises(ValueError, match="note_time"):
        call(notes_cfg, "create_note", title="M", note_date="2026-12-05", note_time="4:00 PM")
    made = call(notes_cfg, "create_note", title="M", note_date="2026-12-05", note_time="16:00")
    with pytest.raises(ValueError, match="note_time"):
        call(notes_cfg, "update_note", note_id=made["id"], note_time="24:00")
    assert call(notes_cfg, "get_note", note_id=made["id"])["note_time"] == "16:00"


def test_mcp_needs_date_comes_back_as_the_rest_error_body(notes_cfg: HostConfig) -> None:
    out = call(notes_cfg, "create_note", title="M", note_time="16:00")
    assert out["error"] == "note_time_needs_date"
    made = call(notes_cfg, "create_note", title="M")
    out = call(notes_cfg, "update_note", note_id=made["id"], note_time="16:00")
    assert out["error"] == "note_time_needs_date"


def test_mcp_clearing_the_date_clears_the_time(notes_cfg: HostConfig) -> None:
    made = call(notes_cfg, "create_note", title="M", note_date="2026-12-05", note_time="16:00")
    out = call(notes_cfg, "update_note", note_id=made["id"], note_date="")
    assert (out["note_date"], out["note_time"]) == (None, None)


def test_mcp_upsert_takes_a_time(notes_cfg: HostConfig) -> None:
    body = upsert_body("d1", note_date="2026-12-05", note_time="16:00").model_dump(
        mode="json", exclude_none=True
    )
    out = call(notes_cfg, "notes_sync_upsert", **body)
    assert out["outcome"] == "created"
    assert call(notes_cfg, "get_note", note_id=out["note_id"])["note_time"] == "16:00"


def test_mcp_rest_binding_turns_the_empty_string_into_the_null_that_clears(ref: Ref) -> None:
    request = mcp.rest_request("update_note", {"note_id": 1, "note_time": ""})
    assert (request.method, request.path, request.json) == (
        "PATCH",
        "/notes/1",
        {"note_time": None},
    )
    created = mcp.rest_request("create_note", {"title": "t", "note_time": "16:00"})
    assert created.json == {"title": "t", "note_time": "16:00"}
