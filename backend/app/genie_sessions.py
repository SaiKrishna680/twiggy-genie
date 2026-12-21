"""Per-user conversation state and a bounded lease for one turn at a time."""

import time
import uuid

from .database import db
from .errors import CommerceError
from .genie_models import Conversation


def read_conversation(user_id):
    with db() as connection:
        row = connection.execute("SELECT state FROM genie_sessions WHERE user_id=?", (user_id,)).fetchone()
    return Conversation.model_validate_json(row["state"]) if row else Conversation()


def claim_conversation(user_id):
    lease = uuid.uuid4().hex
    now = time.time()
    with db(write=True) as connection:
        connection.execute(
            "INSERT INTO genie_sessions(user_id, state) VALUES (?, ?) ON CONFLICT(user_id) DO NOTHING",
            (user_id, Conversation().model_dump_json()),
        )
        row = connection.execute(
            """
            UPDATE genie_sessions SET lease_id=?, lease_expires=?
            WHERE user_id=? AND lease_expires<=? RETURNING state
            """,
            (lease, now + 90, user_id, now),
        ).fetchone()
        if row is None:
            raise CommerceError("GENIE_BUSY", "Another message is still being processed.", 409)
        return lease, Conversation.model_validate_json(row["state"])


def save_conversation(user_id, lease, state):
    with db(write=True) as connection:
        updated = connection.execute(
            """
            UPDATE genie_sessions SET state=?, lease_id=NULL, lease_expires=0
            WHERE user_id=? AND lease_id=?
            """,
            # Keep omitted patch fields distinct from explicit nulls when a turn is resumed.
            (state.model_dump_json(exclude_unset=True), user_id, lease),
        )
        if updated.rowcount != 1:
            raise CommerceError("GENIE_BUSY", "The conversation changed. Refresh it before trying again.", 409)


def release_conversation(user_id, lease):
    with db(write=True) as connection:
        connection.execute(
            "UPDATE genie_sessions SET lease_id=NULL, lease_expires=0 WHERE user_id=? AND lease_id=?",
            (user_id, lease),
        )
