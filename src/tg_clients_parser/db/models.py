"""Row-level models returned by the database repositories."""

from dataclasses import dataclass

import asyncpg

from ..models import Post


@dataclass(frozen=True)
class Delivery:
    """A queued report for a recipient, joined with the post it reports on."""

    post: Post
    next_part: int

    @classmethod
    def from_row(cls, row: asyncpg.Record) -> "Delivery":
        return cls(
            post=Post(
                peer_id=row["peer_id"],
                message_id=row["message_id"],
                published_at=row["published_at"],
                client_name=row["client_name"],
                task=row["task"],
                source=row["source"],
            ),
            next_part=row["next_part"],
        )
