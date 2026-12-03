import csv
import hashlib
from io import StringIO
from pathlib import Path

import pytest

from main import (
    VoteSession,
    export_counts,
    export_partial_counts,
    parse_candidates,
    parse_partial_counts,
    read_candidates,
)


def test_reads_names_skipping_blanks_comments_and_duplicates(
    tmp_path: Path,
) -> None:
    path = tmp_path / "test_candidate.txt"
    path.write_text(
        "\ufeff# Candidates\n\nAlex Morgan\n alex morgan \nJordan Lee\n",
        encoding="utf-8",
    )

    assert read_candidates(path) == ["Alex Morgan", "Jordan Lee"]


def test_rejects_file_without_candidate_names(tmp_path: Path) -> None:
    path = tmp_path / "empty.txt"
    path.write_text("# no candidates\n \n", encoding="utf-8")

    with pytest.raises(ValueError):
        read_candidates(path)


def test_parses_uploaded_candidate_text() -> None:
    assert parse_candidates(
        "# Candidates\n\nAlex Morgan\n alex morgan \nJordan Lee\n"
    ) == ["Alex Morgan", "Jordan Lee"]


def test_exports_header_and_all_candidate_counts() -> None:
    output = export_counts({"Alex Morgan": 2, "Jordan, Lee": 0})

    rows = list(csv.reader(StringIO(output)))
    assert rows[:-1] == [
        ["candidate", "counts"],
        ["Alex Morgan", "2"],
        ["Jordan, Lee", "0"],
    ]
    assert rows[-1] == [
        "# SHA256",
        hashlib.sha256(
            output.rsplit("# SHA256,", 1)[0].encode("utf-8")
        ).hexdigest(),
    ]


def test_partial_counts_round_trip() -> None:
    counts = {"Alex Morgan": 2, "Jordan, Lee": 0}

    assert parse_partial_counts(export_partial_counts(counts)) == counts


def test_rejects_modified_partial_counts() -> None:
    content = export_partial_counts({"Alex": 2}).replace("Alex,2", "Alex,3")

    with pytest.raises(ValueError, match="checksum"):
        parse_partial_counts(content)


def test_rejects_partial_counts_without_checksum() -> None:
    content = "# PARTIAL COUNTS\ncandidate,counts\nAlex,2\n"

    with pytest.raises(ValueError, match="checksum"):
        parse_partial_counts(content)


@pytest.mark.parametrize(
    "content",
    [
        "candidate,counts\nAlex,2\n",
        "# PARTIAL COUNTS\ncandidate,counts\nAlex,-1\n",
        "# PARTIAL COUNTS\ncandidate,counts\nAlex,one\n",
        "# PARTIAL COUNTS\ncandidate,counts\nAlex,1\nalex,2\n",
    ],
)
def test_rejects_invalid_partial_counts(content: str) -> None:
    with pytest.raises(ValueError):
        parse_partial_counts(content)


def test_undo_removes_only_the_most_recent_vote() -> None:
    session = VoteSession(["Alex", "Jordan"])
    session.add_vote("Alex")
    session.add_vote("Jordan")
    session.add_vote("Alex")

    assert session.undo_last_vote() == "Alex"
    assert session.counts == {"Alex": 1, "Jordan": 1}
    assert session.undo_last_vote() == "Jordan"
    assert session.counts == {"Alex": 1, "Jordan": 0}


def test_undo_on_empty_session_is_safe() -> None:
    session = VoteSession(["Alex"])

    assert session.undo_last_vote() is None
    assert session.counts == {"Alex": 0}
