import csv
import hashlib
from io import StringIO
from pathlib import Path

import pytest

from main import (
    VoteSession,
    _parse_partial_counts_data,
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


def test_default_maximum_is_four_votes_per_ballot() -> None:
    session = VoteSession(["Alex", "Jordan"])

    for candidate in ["Alex", "Jordan", "Alex", "Jordan"]:
        session.add_vote(candidate)

    with pytest.raises(ValueError, match="at most 4 votes"):
        session.add_vote("Alex")

    assert session.ballot_count == 1
    assert sum(session.counts.values()) == 4


def test_vote_limit_resets_for_next_ballot_and_counts_both() -> None:
    session = VoteSession(["Alex", "Jordan"], max_votes_per_ballot=2)
    session.add_vote("Alex")
    session.add_vote("Jordan")

    with pytest.raises(ValueError, match="at most 2 votes"):
        session.add_vote("Alex")

    assert session.start_next_ballot()
    session.add_vote("Alex")
    assert session.ballot_count == 2
    assert sum(session.counts.values()) == 3


def test_approving_ballot_records_all_selected_candidates() -> None:
    session = VoteSession(["Alex", "Jordan"], max_votes_per_ballot=3)

    session.approve_ballot(["Alex", "Jordan"])

    assert session.counts == {"Alex": 1, "Jordan": 1}
    assert session.current_ballot == ["Alex", "Jordan"]
    assert session.ballot_count == 1


def test_removing_previous_ballot_removes_all_its_votes() -> None:
    session = VoteSession(["Alex", "Jordan"])
    session.approve_ballot(["Alex", "Jordan"])
    session.start_next_ballot()

    assert session.previous_ballot == ["Alex", "Jordan"]
    assert session.remove_previous_ballot() == ["Alex", "Jordan"]
    assert session.counts == {"Alex": 0, "Jordan": 0}
    assert session.ballot_count == 0
    assert session.last_entry is None
    assert session.previous_ballot is None


def test_removing_previous_ballot_preserves_later_outcome() -> None:
    session = VoteSession(["Alex"])
    session.approve_ballot(["Alex"])
    session.start_next_ballot()
    session.record_ballot_outcome("white")

    assert session.previous_ballot == ["Alex"]
    assert session.remove_previous_ballot() == ["Alex"]
    assert session.counts == {"Alex": 0}
    assert session.white_ballots == 1
    assert session.ballot_count == 1
    assert session.last_entry == ("white", "white")


def test_rejects_oversized_ballot_without_recording_partial_votes() -> None:
    session = VoteSession(["Alex", "Jordan"], max_votes_per_ballot=1)

    with pytest.raises(ValueError, match="at most 1 votes"):
        session.approve_ballot(["Alex", "Jordan"])

    assert session.counts == {"Alex": 0, "Jordan": 0}
    assert session.current_ballot == []


def test_ballot_count_and_undo_follow_recorded_votes() -> None:
    session = VoteSession(["Alex"], max_votes_per_ballot=1)
    session.add_vote("Alex")
    session.start_next_ballot()

    assert session.ballot_count == 1
    assert session.undo_last_vote() == "Alex"
    assert session.ballot_count == 0
    assert session.counts == {"Alex": 0}
    assert not session.start_next_ballot()


def test_rejects_non_positive_maximum_votes_per_ballot() -> None:
    with pytest.raises(ValueError, match="must be positive"):
        VoteSession(["Alex"], max_votes_per_ballot=0)


@pytest.mark.parametrize("outcome", ["white", "invalid"])
def test_recording_ballot_outcome_removes_candidate_votes(
    outcome: str,
) -> None:
    session = VoteSession(["Alex", "Jordan"])
    session.add_vote("Alex")
    session.add_vote("Jordan")

    assert session.record_ballot_outcome(outcome) == 2
    assert session.counts == {"Alex": 0, "Jordan": 0}
    assert session.ballot_count == 1
    assert session.white_ballots == (outcome == "white")
    assert session.invalid_ballots == (outcome == "invalid")
    assert session.last_entry == (outcome, outcome)


def test_undo_removes_white_ballot_and_starts_fresh_ballot() -> None:
    session = VoteSession(["Alex"])
    session.record_ballot_outcome("white")

    assert session.undo_last_entry() == ("white", "white")
    assert session.white_ballots == 0
    assert session.ballot_count == 0
    session.add_vote("Alex")
    assert session.counts == {"Alex": 1}


def test_white_or_invalid_ballot_does_not_consume_next_ballot_limit() -> None:
    session = VoteSession(["Alex", "Jordan"], max_votes_per_ballot=1)
    session.add_vote("Alex")
    session.record_ballot_outcome("invalid")
    session.add_vote("Jordan")

    assert session.counts == {"Alex": 0, "Jordan": 1}
    assert session.ballot_counts == {
        "candidate ballots": 1,
        "white ballots": 0,
        "invalid ballots": 1,
    }


def test_partial_counts_round_trip_ballot_totals() -> None:
    counts = {"Alex": 2, "Jordan": 0}
    ballot_counts = {
        "candidate ballots": 1,
        "white ballots": 2,
        "invalid ballots": 3,
    }

    assert _parse_partial_counts_data(
        export_partial_counts(counts, ballot_counts)
    ) == (counts, ballot_counts, True)


def test_rejects_partial_file_with_only_ballot_metadata() -> None:
    content = export_partial_counts(
        {},
        {
            "candidate ballots": 0,
            "white ballots": 0,
            "invalid ballots": 0,
        },
    )

    with pytest.raises(ValueError, match="no candidates"):
        parse_partial_counts(content)


def test_final_export_includes_white_and_invalid_ballot_totals() -> None:
    output = export_counts(
        {"Alex": 1},
        {
            "candidate ballots": 1,
            "white ballots": 2,
            "invalid ballots": 1,
        },
    )

    rows = list(csv.reader(StringIO(output)))
    assert rows[-5:-1] == [
        ["# BALLOT COUNTS"],
        ["candidate ballots", "1"],
        ["white ballots", "2"],
        ["invalid ballots", "1"],
    ]
