"""Make-up sessions for a closed batch of resident inquiries.

A batch is registered household by household at the desk. Each household points
at one of its own question turns; the desk accepts the registration only while
that original question still yields an issuable answer. Closing the batch
freezes the judgement: a household is *pending* when its registered question can
no longer be answered issuably at that moment, which includes a household whose
reading eligibility has lapsed. A plain renewal changes the proof but not the
answer, so it never adds a pending household.

Mutual-aid groups then apply with fixed, public rosters. The street may publish
an opened group together with the exact number of pending households in that
group, but never with their identities. A board is publishable only when the
published counts, the public rosters and a household's own close-time situation
leave every neighbour's situation undecided: for each neighbour both "needs
make-up" and "does not" must remain consistent, and a household must not have to
reason about why the street picked a group. The service chooses the opened
groups, balancing the number of sessions against the number of pending
households that reach at least one session.
"""
import json

from ..errors import ServiceError
from . import decisions, desk, index, releases


# The desk serves households. When the two objectives cannot coincide the number
# of households reached is kept, then the number of sessions. The private
# inspection reports both lexicographic optima so the trade-off is auditable.
PRIORITY = "households"
MAX_HOUSEHOLDS = 12
MAX_GROUPS = 8


def configure(db):
    db.execute("""CREATE TABLE IF NOT EXISTS makeup_batches (
        id TEXT PRIMARY KEY, shelf TEXT NOT NULL REFERENCES live_shelf(id),
        status TEXT NOT NULL CHECK(status IN ('open','closed')),
        opened_clock INTEGER NOT NULL, closed_clock INTEGER, closed_edition TEXT,
        board INTEGER NOT NULL DEFAULT 0
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS makeup_households (
        batch TEXT NOT NULL REFERENCES makeup_batches(id), position INTEGER NOT NULL,
        actor TEXT NOT NULL, file TEXT NOT NULL REFERENCES question_files(id),
        turn INTEGER NOT NULL, channel TEXT NOT NULL, request TEXT NOT NULL,
        registered_clock INTEGER NOT NULL, pending INTEGER, close_state TEXT,
        PRIMARY KEY(batch,actor), UNIQUE(batch,position)
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS makeup_groups (
        batch TEXT NOT NULL REFERENCES makeup_batches(id), id TEXT NOT NULL,
        roster TEXT NOT NULL, applied_clock INTEGER NOT NULL, opened_board INTEGER,
        PRIMARY KEY(batch,id)
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS makeup_board_entries (
        batch TEXT NOT NULL REFERENCES makeup_batches(id), board INTEGER NOT NULL,
        ordinal INTEGER NOT NULL, grp TEXT NOT NULL, pending_count INTEGER NOT NULL,
        PRIMARY KEY(batch,board,grp), UNIQUE(batch,board,ordinal)
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS makeup_attendance (
        batch TEXT NOT NULL, actor TEXT NOT NULL, grp TEXT NOT NULL, board INTEGER NOT NULL,
        turn INTEGER NOT NULL, file TEXT NOT NULL, proof TEXT NOT NULL,
        PRIMARY KEY(batch,actor),
        FOREIGN KEY(batch,actor) REFERENCES makeup_households(batch,actor)
    )""")


def _one(data, names):
    present = [name for name in names if name in data]
    if len(present) != 1:
        raise ValueError("Provide one of " + ", ".join(names))
    return data[present[0]]


def _clean(data, required, optional=()):
    """Read the first spelling of each field and reject unknown fields."""
    if not isinstance(data, dict):
        raise ValueError("Expected an object")
    chosen, allowed = {}, set(optional)
    for names in required:
        allowed |= set(names)
        chosen[names[0]] = _one(data, names)
    unknown = data.keys() - allowed
    if unknown:
        raise ValueError(f"Unknown fields {sorted(unknown)}")
    return chosen


def _batch(db, name):
    row = db.execute("SELECT * FROM makeup_batches WHERE id=?", (releases.key(name),)).fetchone()
    if row is None:
        raise ServiceError(404, "batch_unknown", "Make-up batch is unavailable")
    return dict(row)


def _households(db, batch):
    return [dict(row) for row in db.execute(
        "SELECT * FROM makeup_households WHERE batch=? ORDER BY position", (batch,))]


def _groups(db, batch):
    return [dict(row) | {"roster": json.loads(row["roster"])} for row in db.execute(
        "SELECT * FROM makeup_groups WHERE batch=? ORDER BY rowid", (batch,))]


def open_batch(db, data):
    """Open an empty batch on a shelf, or report the existing batch unchanged."""
    values = _clean(data, (("batch", "batch_id", "id"), ("shelf",)))
    name, shelf = releases.key(values["batch"]), releases.head(db, values["shelf"])
    known = db.execute("SELECT * FROM makeup_batches WHERE id=?", (name,)).fetchone()
    if known:
        if known["shelf"] != shelf["id"]:
            raise ServiceError(409, "batch_conflict", "Batch belongs to another shelf")
        return {"batch": name, "shelf": shelf["id"], "status": known["status"],
                "opened_clock": known["opened_clock"], "changed": False}
    db.execute("INSERT INTO makeup_batches VALUES(?,?,'open',?,NULL,NULL,0)",
               (name, shelf["id"], shelf["clock"]))
    return {"batch": name, "shelf": shelf["id"], "status": "open",
            "opened_clock": shelf["clock"], "changed": True}


def register_household(db, data):
    """Register one household's chosen question turn while it is still issuable."""
    values = _clean(data, (("batch", "batch_id", "id"), ("actor", "household", "reader"),
                           ("file", "question", "question_file"), ("turn",)))
    batch = _batch(db, values["batch"])
    if batch["status"] != "open":
        raise ServiceError(409, "batch_closed", "Households cannot join a closed batch")
    actor, name = releases.key(values["actor"]), releases.key(values["file"])
    turn = releases.integer(values["turn"], 1)
    known = db.execute("SELECT * FROM makeup_households WHERE batch=? AND actor=?",
                       (batch["id"], actor)).fetchone()
    if known:
        if (known["file"], known["turn"]) != (name, turn):
            raise ServiceError(409, "household_conflict", "Household already registered another question")
        return {"batch": batch["id"], "actor": actor, "file": name, "turn": turn, "changed": False}
    file = desk.own_file(db, name, actor)
    if file["shelf"] != batch["shelf"]:
        raise ServiceError(409, "shelf_mismatch", "Question file belongs to another shelf")
    saved = desk._turn(db, file, turn)
    request = {"shelf": file["shelf"], "actor": actor, "channel": file["channel"],
               "query": json.loads(saved["request"])}
    answer = index.answer(db, request)
    if not answer["decision"]["issuable"]:
        raise ServiceError(409, "question_not_issuable", "The original question is not issuable now")
    count = db.execute("SELECT count(*) FROM makeup_households WHERE batch=?",
                       (batch["id"],)).fetchone()[0]
    if count >= MAX_HOUSEHOLDS:
        raise ServiceError(409, "batch_full", "A batch holds at most 12 households")
    db.execute("INSERT INTO makeup_households VALUES(?,?,?,?,?,?,?,?,NULL,NULL)",
               (batch["id"], count, actor, name, turn, file["channel"],
                json.dumps(request["query"], ensure_ascii=False, sort_keys=True, separators=(",", ":")),
                releases.head(db, batch["shelf"])["clock"]))
    return {"batch": batch["id"], "actor": actor, "file": name, "turn": turn,
            "position": count, "changed": True}


def _recheck(db, batch, household):
    request = {"shelf": batch["shelf"], "actor": household["actor"],
               "channel": household["channel"], "query": json.loads(household["request"])}
    try:
        answer = index.answer(db, request)
    except ServiceError as exc:
        if exc.status != 403:
            raise
        return False, "profile_unavailable"
    return bool(answer["decision"]["issuable"]), answer["decision"]["state"]


def close_batch(db, data):
    """Freeze which households still lack an issuable answer at the close clock."""
    values = _clean(data, (("batch", "batch_id", "id"),))
    batch = _batch(db, values["batch"])
    if batch["status"] == "closed":
        return _batch_summary(db, batch) | {"changed": False}
    shelf = releases.head(db, batch["shelf"])
    households = _households(db, batch["id"])
    if not households:
        raise ServiceError(409, "batch_empty", "Register at least one household first")
    for household in households:
        issuable, state = _recheck(db, batch, household)
        db.execute("UPDATE makeup_households SET pending=?,close_state=? WHERE batch=? AND actor=?",
                   (int(not issuable), state, batch["id"], household["actor"]))
    db.execute("UPDATE makeup_batches SET status='closed',closed_clock=?,closed_edition=? WHERE id=?",
               (shelf["clock"], shelf["active"], batch["id"]))
    return _batch_summary(db, _batch(db, batch["id"])) | {"changed": True}


def _batch_summary(db, batch):
    rows = db.execute("SELECT actor,pending FROM makeup_households WHERE batch=? ORDER BY position",
                      (batch["id"],)).fetchall()
    return {"batch": batch["id"], "shelf": batch["shelf"], "status": batch["status"],
            "households": len(rows), "pending_count": sum(1 for row in rows if row["pending"] == 1)}


def register_group(db, data):
    """Record a group's fixed public roster; its session opens with a board."""
    values = _clean(data, (("batch", "batch_id", "id"), ("group", "group_id", "name"),
                           ("roster", "members", "households")))
    batch = _batch(db, values["batch"])
    name = releases.key(values["group"])
    roster = decisions.keys(values["roster"], maximum=MAX_HOUSEHOLDS)
    households = {row["actor"] for row in _households(db, batch["id"])}
    if any(actor not in households for actor in roster):
        raise ValueError("Every roster member must be a registered household")
    encoded = json.dumps(roster, ensure_ascii=False, separators=(",", ":"))
    known = db.execute("SELECT * FROM makeup_groups WHERE batch=? AND id=?", (batch["id"], name)).fetchone()
    if known:
        if known["roster"] != encoded:
            raise ServiceError(409, "group_conflict", "A group roster is fixed once applied")
        return {"batch": batch["id"], "group": name, "roster": roster,
                "opened": known["opened_board"] is not None, "changed": False}
    count = db.execute("SELECT count(*) FROM makeup_groups WHERE batch=?", (batch["id"],)).fetchone()[0]
    if count >= MAX_GROUPS:
        raise ServiceError(409, "group_limit", "A batch admits at most 8 groups")
    db.execute("INSERT INTO makeup_groups VALUES(?,?,?,?,NULL)",
               (batch["id"], name, encoded, releases.head(db, batch["shelf"])["clock"]))
    return {"batch": batch["id"], "group": name, "roster": roster, "opened": False, "changed": True}


def _positions(db, batch):
    """Return household rows and group rosters as household index lists."""
    households = _households(db, batch["id"])
    index_of = {row["actor"]: position for position, row in enumerate(households)}
    groups = []
    for group in _groups(db, batch["id"]):
        groups.append({"id": group["id"], "roster": group["roster"],
                       "indices": [index_of[actor] for actor in group["roster"]],
                       "opened": group["opened_board"] is not None})
    return households, groups


def _equation(indices, count, total):
    rmask = 0
    for position in indices:
        rmask |= 1 << position
    mask = 0
    for assignment in range(total):
        if (assignment & rmask).bit_count() == count:
            mask |= 1 << assignment
    return mask


def _private(feasible, size, truth, variables):
    """Every household must leave each neighbour's status undecided."""
    for viewer in range(size):
        known = feasible & variables[viewer][truth[viewer]]
        if not known:
            return False
        for neighbour in range(size):
            if neighbour == viewer:
                continue
            if not known & variables[neighbour][0] or not known & variables[neighbour][1]:
                return False
    return True


def _select(db, batch):
    """Score every privately publishable extension of the published board.

    A published count can only remove feasible close-time situations, so privacy
    is downward closed: a set of groups is publishable only if all its subsets
    are. That lets the search skip supersets of rejected sets.
    """
    households, groups = _positions(db, batch)
    size = len(households)
    total = 1 << size
    truth = [int(row["pending"] or 0) for row in households]
    variables = [[0, 0] for _ in range(size)]
    for assignment in range(total):
        bit = 1 << assignment
        for position in range(size):
            variables[position][(assignment >> position) & 1] |= bit
    base = (1 << total) - 1
    prior_sessions, covered = 0, set()
    for entry in db.execute("SELECT grp,pending_count FROM makeup_board_entries WHERE batch=? "
                            "ORDER BY board,ordinal", (batch["id"],)):
        group = next(item for item in groups if item["id"] == entry["grp"])
        base &= _equation(group["indices"], entry["pending_count"], total)
    for group in groups:
        if group["opened"]:
            prior_sessions += 1
            covered |= {index for index in group["indices"] if truth[index]}
    slots = [group["id"] for group in groups if not group["opened"]]
    pending_of, count_of, masks = {}, {}, {}
    for group in groups:
        if not group["opened"]:
            pending_of[group["id"]] = {index for index in group["indices"] if truth[index]}
            count_of[group["id"]] = len(pending_of[group["id"]])
            masks[group["id"]] = _equation(group["indices"], count_of[group["id"]], total)
    feasibility, allowed = {0: base}, {0: True}
    best = {"sessions": None, PRIORITY: None}
    for selection in sorted(range(1, 1 << len(slots)), key=int.bit_count):
        low = selection & -selection
        feasibility[selection] = feasibility[selection ^ low] & masks[slots[low.bit_length() - 1]]
        blocked = False
        remaining = selection
        while remaining:
            bit = remaining & -remaining
            if not allowed.get(selection ^ bit, True):
                blocked = True
                break
            remaining ^= bit
        allowed[selection] = False if blocked else _private(
            feasibility[selection], size, truth, variables)
        if not allowed[selection]:
            continue
        members = [slots[position] for position in range(len(slots)) if selection >> position & 1]
        sessions = prior_sessions + len(members)
        reached = covered.union(*(pending_of[name] for name in members))
        for priority in best:
            key = ((-sessions, -len(reached)) if priority == "sessions"
                   else (-len(reached), -sessions))
            candidate = (key, tuple(sorted(members)), sessions, len(reached), members)
            if best[priority] is None or candidate < best[priority]:
                best[priority] = candidate
    chosen = best[PRIORITY]
    plans = {}
    for priority in ("sessions", PRIORITY):
        value = best[priority]
        plans[priority] = ({"groups": list(value[4]), "sessions": value[2],
                            "households": value[3]} if value
                           else {"groups": [], "sessions": prior_sessions,
                                 "households": len(covered)})
    return {"plans": plans, "chosen": list(chosen[4]) if chosen else [],
            "prior_sessions": prior_sessions, "prior_households": len(covered),
            "counts": count_of}


def publish_board(db, data):
    """Publish the next board of opened groups without naming pending households.

    Groups applied since the previous board become eligible. The service re-runs
    its private selection over every group not yet opened and appends the chosen
    counts as a new numbered board. Previously published sessions and reached
    households carry over. When nothing can be added privately no board opens.
    """
    values = _clean(data, (("batch", "batch_id", "id"),))
    batch = _batch(db, values["batch"])
    if batch["status"] != "closed":
        raise ServiceError(409, "batch_open", "Close the batch before publishing sessions")
    result = _select(db, batch)
    members = result["chosen"]
    plan = result["plans"][PRIORITY]
    if not members:
        return {"batch": batch["id"], "board": batch["board"], "opened": [],
                "published": False, "changed": False,
                "sessions": plan["sessions"], "households": plan["households"]}
    number = batch["board"] + 1
    for ordinal, name in enumerate(members, 1):
        db.execute("INSERT INTO makeup_board_entries VALUES(?,?,?,?,?)",
                   (batch["id"], number, ordinal, name, result["counts"][name]))
        db.execute("UPDATE makeup_groups SET opened_board=? WHERE batch=? AND id=?",
                   (number, batch["id"], name))
    db.execute("UPDATE makeup_batches SET board=? WHERE id=?", (number, batch["id"]))
    return {"batch": batch["id"], "board": number, "opened": members, "published": True,
            "changed": True, "sessions": plan["sessions"], "households": plan["households"]}


def read_board(db, data):
    """Show every posted board of opened group names with their pending counts."""
    values = _clean(data, (("batch", "batch_id", "id"),))
    batch = _batch(db, values["batch"])
    entries = [dict(row) for row in db.execute(
        "SELECT board,ordinal,grp,pending_count FROM makeup_board_entries WHERE batch=? "
        "ORDER BY board,ordinal", (batch["id"],))]
    boards = {}
    for entry in entries:
        boards.setdefault(entry["board"], []).append(
            {"group": entry["grp"], "pending_count": entry["pending_count"]})
    return {"batch": batch["id"], "board": batch["board"],
            "boards": [{"board": number, "sessions": rows} for number, rows in boards.items()]}


def choose_sessions(db, data):
    """Privately report both optima: most sessions, or most households reached."""
    values = _clean(data, (("batch", "batch_id", "id"),))
    batch = _batch(db, values["batch"])
    if batch["status"] != "closed":
        raise ServiceError(409, "batch_open", "Close the batch before choosing sessions")
    plans = _select(db, batch)["plans"]
    return {"batch": batch["id"], "priority": PRIORITY,
            "most_sessions": plans["sessions"], "most_households": plans[PRIORITY]}


def inspect_batch(db, data):
    """Desk-private inspection: which registered households need make-up."""
    values = _clean(data, (("batch", "batch_id", "id"),))
    batch = _batch(db, values["batch"])
    rows = [dict(row) for row in db.execute(
        "SELECT position,actor,file,turn,pending,close_state FROM makeup_households "
        "WHERE batch=? ORDER BY position", (batch["id"],))]
    return _batch_summary(db, batch) | {
        "pending": [row["actor"] for row in rows if row["pending"] == 1],
        "members": [{"actor": row["actor"], "file": row["file"], "turn": row["turn"],
                     "pending": None if row["pending"] is None else bool(row["pending"]),
                     "close_state": row["close_state"]} for row in rows]}


def household_view(db, data):
    """A household reads its own registration, close-time situation and session."""
    values = _clean(data, (("batch", "batch_id", "id"), ("actor", "household", "reader")))
    batch = _batch(db, values["batch"])
    actor = releases.key(values["actor"])
    row = db.execute("SELECT * FROM makeup_households WHERE batch=? AND actor=?",
                     (batch["id"], actor)).fetchone()
    if row is None:
        raise ServiceError(404, "household_unknown", "Household is not registered in this batch")
    record = dict(row)
    served = db.execute("SELECT grp,board,turn,file FROM makeup_attendance WHERE batch=? AND actor=?",
                        (batch["id"], actor)).fetchone()
    return {"batch": batch["id"], "actor": actor, "file": record["file"], "turn": record["turn"],
            "status": batch["status"],
            "pending": None if record["pending"] is None else bool(record["pending"]),
            "close_state": record["close_state"], "board": batch["board"],
            "session": dict(served) if served else None}


def _own_file_row(db, name, actor):
    row = db.execute("SELECT * FROM question_files WHERE id=? AND actor=?", (name, actor)).fetchone()
    if row is None:
        raise ServiceError(404, "question_file_unknown", "Question file is unavailable")
    return dict(row)


def serve_household(db, data):
    """Serve one pending household at one opened session.

    Only a household pending at close and on the roster may use the session. A
    household whose registered question still cannot be answered issuably keeps
    its opportunity: nothing is recorded and a later attempt may succeed. Once
    the answer is issuable a new turn answering the registration question is
    appended to the original file. A concurrent or repeated attempt after
    success returns the same attendance without adding another turn.
    """
    values = _clean(data, (("batch", "batch_id", "id"), ("actor", "household", "reader"),
                           ("group", "group_id", "session")))
    batch = _batch(db, values["batch"])
    if batch["status"] != "closed":
        raise ServiceError(409, "batch_open", "Sessions open only after the batch closes")
    actor, group_name = releases.key(values["actor"]), releases.key(values["group"])
    household = db.execute("SELECT * FROM makeup_households WHERE batch=? AND actor=?",
                           (batch["id"], actor)).fetchone()
    if household is None:
        raise ServiceError(404, "household_unknown", "Household is not registered in this batch")
    group = db.execute("SELECT * FROM makeup_groups WHERE batch=? AND id=?",
                       (batch["id"], group_name)).fetchone()
    if group is None:
        raise ServiceError(404, "group_unknown", "Group did not apply to this batch")
    if group["opened_board"] is None:
        raise ServiceError(409, "session_unopened", "The group has no opened session")
    if actor not in json.loads(group["roster"]):
        raise ServiceError(403, "not_on_roster", "Household is not on this session roster")
    if not household["pending"]:
        raise ServiceError(409, "not_pending", "Household has no make-up need for this batch")
    served = db.execute("SELECT grp,board,turn,file FROM makeup_attendance WHERE batch=? AND actor=?",
                        (batch["id"], actor)).fetchone()
    if served:
        return {"batch": batch["id"], "actor": actor, "state": "attended", "changed": False,
                "session": served["grp"], "board": served["board"], "turn": served["turn"],
                "file": served["file"]}
    file = _own_file_row(db, household["file"], actor)
    saved, answer = desk.reissue(db, file, json.loads(household["request"]))
    if saved is None:
        raise ServiceError(409, "makeup_not_issuable",
                           "The registered question still has no issuable answer")
    db.execute("INSERT INTO makeup_attendance VALUES(?,?,?,?,?,?,?)",
               (batch["id"], actor, group_name, group["opened_board"], saved["turn"],
                file["id"], answer["proof"]))
    return {"batch": batch["id"], "actor": actor, "state": "attended", "changed": True,
            "session": group_name, "board": group["opened_board"], "turn": saved["turn"],
            "file": file["id"], "decision": answer["decision"]}
