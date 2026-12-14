from __future__ import annotations

import argparse
import csv
import hashlib
import hmac
import multiprocessing
from datetime import datetime
from io import StringIO
from pathlib import Path

from nicegui import events, native, ui

PARTIAL_COUNTS_MARKER = "# PARTIAL COUNTS"
CSV_CHECKSUM_MARKER = "# SHA256"
DEFAULT_MAX_VOTES_PER_BALLOT = 4


def _append_checksum(text: str) -> str:
    checksum = hashlib.sha256(text.encode("utf-8")).hexdigest()
    return f"{text}{CSV_CHECKSUM_MARKER},{checksum}\n"


def _verify_checksum(text: str) -> str:
    lines = text.splitlines(keepends=True)
    if not lines:
        raise ValueError("The CSV checksum is missing or invalid.")

    checksum_row = lines[-1].rstrip("\r\n")
    try:
        row = next(csv.reader([checksum_row]))
    except csv.Error as error:
        raise ValueError("The CSV checksum is missing or invalid.") from error
    if len(row) != 2 or row[0] != CSV_CHECKSUM_MARKER or len(row[1]) != 64:
        raise ValueError("The CSV checksum is missing or invalid.")

    payload = "".join(lines[:-1])
    expected = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    if not hmac.compare_digest(row[1], expected):
        raise ValueError(
            "The CSV checksum does not match; the file may have been modified."
        )
    return payload


def parse_candidates(text: str) -> list[str]:
    """Parse candidate names, skipping comments, blanks, and duplicates."""
    names: list[str] = []
    seen: set[str] = set()
    for line in text.splitlines():
        name = line.strip()
        key = name.casefold()
        if name and not name.startswith("#") and key not in seen:
            names.append(name)
            seen.add(key)
    if not names:
        raise ValueError(
            "The selected file does not contain any candidate names."
        )
    return names


def read_candidates(path: Path) -> list[str]:
    return parse_candidates(path.read_text(encoding="utf-8-sig"))


def export_counts(
    counts: dict[str, int],
    ballot_counts: dict[str, int] | None = None,
) -> str:
    output = StringIO(newline="")
    writer = csv.writer(output, lineterminator="\n")
    writer.writerow(("candidate", "counts"))
    writer.writerows(counts.items())
    if ballot_counts is not None:
        writer.writerow(("# BALLOT COUNTS",))
        writer.writerows(ballot_counts.items())
    return _append_checksum(output.getvalue())


def export_partial_counts(
    counts: dict[str, int],
    ballot_counts: dict[str, int] | None = None,
) -> str:
    output = StringIO(newline="")
    writer = csv.writer(output, lineterminator="\n")
    writer.writerow((PARTIAL_COUNTS_MARKER,))
    writer.writerow(("candidate", "counts"))
    writer.writerows(counts.items())
    if ballot_counts is not None:
        writer.writerow(("# BALLOT COUNTS",))
        writer.writerows(ballot_counts.items())
    return _append_checksum(output.getvalue())


def _parse_partial_counts_data(
    text: str,
) -> tuple[dict[str, int], dict[str, int], bool]:
    text = _verify_checksum(text)
    rows = [
        row
        for row in csv.reader(StringIO(text))
        if row and any(cell.strip() for cell in row)
    ]
    if not rows or rows[0] != [PARTIAL_COUNTS_MARKER]:
        raise ValueError("The selected file is not marked as a partial count.")
    if len(rows) < 3 or rows[1] != ["candidate", "counts"]:
        raise ValueError(
            "The partial count file has an invalid header or no candidates."
        )

    counts: dict[str, int] = {}
    seen: set[str] = set()
    ballot_counts: dict[str, int] = {}
    ballot_metadata_seen = False
    metadata_rows = False
    expected_ballot_counts = {
        "candidate ballots",
        "white ballots",
        "invalid ballots",
    }
    for row in rows[2:]:
        if row == ["# BALLOT COUNTS"]:
            if metadata_rows:
                raise ValueError(
                    "The partial count has duplicate ballot totals."
                )
            metadata_rows = True
            ballot_metadata_seen = True
            continue
        if len(row) != 2:
            raise ValueError(
                "Each partial count row must have a name and count."
            )
        try:
            count = int(row[1])
        except ValueError as error:
            raise ValueError(f"Invalid count for {row[0]}.") from error
        if count < 0:
            raise ValueError(f"The count for {row[0]} cannot be negative.")
        name = row[0].strip()
        if metadata_rows:
            if name not in expected_ballot_counts or name in ballot_counts:
                raise ValueError("The partial count has invalid ballot totals.")
            ballot_counts[name] = count
            continue
        key = name.casefold()
        if not name or key in seen:
            raise ValueError(
                "Partial count files must have unique, non-empty candidates."
            )
        counts[name] = count
        seen.add(key)
    if ballot_metadata_seen and set(ballot_counts) != expected_ballot_counts:
        raise ValueError("The partial count has incomplete ballot totals.")
    if not counts:
        raise ValueError(
            "The partial count file has an invalid header or no candidates."
        )
    return counts, ballot_counts, ballot_metadata_seen


def parse_partial_counts(text: str) -> dict[str, int]:
    counts, _, _ = _parse_partial_counts_data(text)
    return counts


class VoteSession:
    def __init__(
        self,
        candidates: list[str],
        max_votes_per_ballot: int = DEFAULT_MAX_VOTES_PER_BALLOT,
        ballot_counts: dict[str, int] | None = None,
    ) -> None:
        if max_votes_per_ballot < 1:
            raise ValueError("The maximum votes per ballot must be positive.")
        self.counts = {name: 0 for name in candidates}
        self.history: list[tuple[str, str]] = []
        self.max_votes_per_ballot = max_votes_per_ballot
        self.ballots: list[list[str]] = [[]]
        self._ballot_history: list[list[tuple[str, str]]] = [[]]
        ballot_counts = ballot_counts or {}
        self._previous_candidate_ballots = ballot_counts.get(
            "candidate ballots", 0
        )
        self.white_ballots = ballot_counts.get("white ballots", 0)
        self.invalid_ballots = ballot_counts.get("invalid ballots", 0)

    @property
    def current_ballot(self) -> list[str]:
        return self.ballots[-1]

    @property
    def previous_ballot(self) -> list[str] | None:
        return next(
            (ballot for ballot in reversed(self.ballots[:-1]) if ballot),
            None,
        )

    @property
    def candidate_ballot_count(self) -> int:
        return self._previous_candidate_ballots + sum(
            bool(ballot) for ballot in self.ballots
        )

    @property
    def ballot_count(self) -> int:
        return (
            self.candidate_ballot_count
            + self.white_ballots
            + self.invalid_ballots
        )

    @property
    def ballot_counts(self) -> dict[str, int]:
        return {
            "candidate ballots": self.candidate_ballot_count,
            "white ballots": self.white_ballots,
            "invalid ballots": self.invalid_ballots,
        }

    @property
    def last_entry(self) -> tuple[str, str] | None:
        return self.history[-1] if self.history else None

    def add_vote(self, candidate: str) -> None:
        if len(self.current_ballot) >= self.max_votes_per_ballot:
            raise ValueError(
                f"A ballot can contain at most "
                f"{self.max_votes_per_ballot} votes."
            )
        self.counts[candidate] += 1
        entry = ("vote", candidate)
        self.history.append(entry)
        self.current_ballot.append(candidate)
        self._ballot_history[-1].append(entry)

    def approve_ballot(self, candidates: list[str]) -> None:
        if not candidates:
            raise ValueError("A ballot must include at least one candidate.")
        if (
            len(self.current_ballot) + len(candidates)
            > self.max_votes_per_ballot
        ):
            raise ValueError(
                f"A ballot can contain at most "
                f"{self.max_votes_per_ballot} votes."
            )
        unknown = [
            candidate
            for candidate in candidates
            if candidate not in self.counts
        ]
        if unknown:
            raise ValueError(f"Unknown candidate: {unknown[0]}.")
        for candidate in candidates:
            self.add_vote(candidate)

    def record_ballot_outcome(self, outcome: str) -> int:
        if outcome not in {"white", "invalid"}:
            raise ValueError("Ballot outcome must be white or invalid.")
        removed_votes = len(self.current_ballot)
        for candidate in self.current_ballot:
            self.counts[candidate] -= 1
            self.history.pop()
        self.current_ballot.clear()
        self._ballot_history[-1].clear()
        if outcome == "white":
            self.white_ballots += 1
        else:
            self.invalid_ballots += 1
        self.history.append((outcome, outcome))
        self.ballots.append([])
        self._ballot_history.append([])
        return removed_votes

    def start_next_ballot(self) -> bool:
        if not self.current_ballot:
            return False
        self.ballots.append([])
        self._ballot_history.append([])
        return True

    def remove_previous_ballot(self) -> list[str] | None:
        for ballot_index in range(len(self.ballots) - 2, -1, -1):
            ballot = self.ballots[ballot_index]
            if not ballot:
                continue
            removed_candidates = ballot.copy()
            removed_entries = {
                id(entry) for entry in self._ballot_history[ballot_index]
            }
            for candidate in removed_candidates:
                self.counts[candidate] -= 1
            self.history = [
                entry
                for entry in self.history
                if id(entry) not in removed_entries
            ]
            ballot.clear()
            self._ballot_history[ballot_index].clear()
            return removed_candidates
        return None

    def undo_last_entry(self) -> tuple[str, str] | None:
        if not self.history:
            return None
        entry = self.history.pop()
        kind, value = entry
        if kind == "vote":
            self.counts[value] -= 1
            for ballot_index in range(len(self.ballots) - 1, -1, -1):
                if self.ballots[ballot_index]:
                    self.ballots[ballot_index].pop()
                    self._ballot_history[ballot_index].pop()
                    break
        elif kind == "white":
            self.white_ballots -= 1
        else:
            self.invalid_ballots -= 1
        return entry

    def undo_last_vote(self) -> str | None:
        if not self.history or self.history[-1][0] != "vote":
            return None
        entry = self.undo_last_entry()
        return entry[1] if entry else None


class VoteCounterPage:
    def __init__(
        self,
        max_votes_per_ballot: int = DEFAULT_MAX_VOTES_PER_BALLOT,
    ) -> None:
        self.candidates: list[str] = []
        self.max_votes_per_ballot = max_votes_per_ballot
        self.session = VoteSession([], max_votes_per_ballot)
        self.selected_candidate: str | None = None
        self.selected_candidates: list[str] = []
        self.pending_delete: tuple[str, str] | None = None
        self.pending_ballot_outcome: str | None = None

        ui.add_head_html("""
            <style>
                body { background: #f4f7fb; color: #172033; }
                .vote-card { border: 1px solid #e6eaf0; border-radius: 20px; }
                .candidate-option { border: 1px solid #e6eaf0; border-radius: 12px; }
            </style>
            <script>
                window.addEventListener('beforeunload', (event) => {
                    event.preventDefault();
                    event.returnValue = '';
                });
            </script>
        """)
        ui.keyboard(on_key=self._on_key, ignore=[])

        with ui.column().classes("w-full max-w-6xl mx-auto gap-6 p-5 md:p-8"):
            with ui.row().classes("w-full items-center justify-between"):
                with ui.row().classes("items-center gap-3"):
                    ui.icon("how_to_vote").classes("text-3xl text-blue-700")
                    with ui.column().classes("gap-0"):
                        ui.label("Polling station").classes(
                            "text-sm text-slate-500"
                        )
                        ui.label("Vote counter").classes(
                            "text-2xl font-bold text-slate-900"
                        )
                with ui.row().classes("items-center gap-2"):
                    ui.upload(
                        on_upload=self._handle_upload,
                        auto_upload=True,
                        max_file_size=1_000_000,
                        label="Load candidate list",
                    ).props('accept=".txt"').classes("max-w-xs")
                    ui.upload(
                        on_upload=self._handle_partial_upload,
                        auto_upload=True,
                        max_file_size=1_000_000,
                        label="Resume partial count",
                    ).props('accept=".csv"').classes("max-w-xs")
                    ui.button(
                        "Finish count",
                        icon="task_alt",
                        on_click=lambda: self.finish_dialog.open(),
                    ).props("outline")

            self.partial_warning = ui.label().classes(
                "w-full rounded-xl bg-amber-100 px-4 py-3 text-sm font-semibold text-amber-950"
            )
            self.partial_warning.set_visibility(False)

            with ui.row().classes(
                "w-full items-center gap-2 rounded-xl bg-amber-50 px-4 py-3"
            ):
                ui.icon("info").classes("text-amber-700")
                ui.label(
                    "This tally is held in memory only. Export a CSV before closing the app."
                ).classes("text-sm text-amber-900")

            with ui.element("div").classes(
                "grid w-full grid-cols-1 gap-6 lg:grid-cols-5"
            ):
                with ui.card().classes(
                    "vote-card w-full gap-5 p-6 lg:col-span-3"
                ):
                    with ui.column().classes("gap-1"):
                        ui.label("Prepare a ballot").classes(
                            "text-xl font-semibold"
                        )
                        ui.label(
                            "Select all candidates for this ballot, then approve it once."
                        ).classes("text-sm text-slate-500")
                        self.current_ballot_label = ui.label().classes(
                            "text-sm font-semibold text-blue-700"
                        )
                    self.search_input = (
                        ui
                        .input(
                            label="Candidate name",
                            placeholder="Type to search…",
                            on_change=self._update_matches,
                        )
                        .props("outlined clearable")
                        .classes("w-full")
                    )
                    self.suggestions = ui.column().classes("w-full gap-2")
                    with ui.card().classes(
                        "w-full gap-3 rounded-xl bg-slate-50 p-4 shadow-none"
                    ):
                        ui.label("Ballot review").classes(
                            "text-sm font-semibold text-slate-700"
                        )
                        self.ballot_preview = ui.column().classes(
                            "w-full gap-2"
                        )
                        self.confirmation = ui.column().classes("w-full gap-3")
                        with ui.row().classes("w-full flex-wrap gap-2"):
                            ui.button(
                                "White ballot",
                                icon="check_box_outline_blank",
                                on_click=lambda: self._mark_ballot_outcome(
                                    "white"
                                ),
                            ).props("outline color=primary")
                            ui.button(
                                "Invalid ballot",
                                icon="block",
                                on_click=lambda: self._mark_ballot_outcome(
                                    "invalid"
                                ),
                            ).props("outline color=negative")

                    ui.separator()
                    ui.label("Previous ballot").classes(
                        "text-sm font-semibold text-slate-700"
                    )
                    self.previous_ballot_preview = ui.column().classes(
                        "w-full gap-2"
                    )
                    self.remove_previous_ballot_button = (
                        ui
                        .button(
                            "Remove previous ballot",
                            icon="delete",
                            on_click=self._ask_remove_previous_ballot,
                        )
                        .props("flat color=negative")
                        .classes("self-start")
                    )

                with ui.card().classes(
                    "vote-card w-full gap-4 p-6 lg:col-span-2"
                ):
                    with ui.row().classes(
                        "w-full items-center justify-between"
                    ):
                        with ui.column().classes("gap-0"):
                            ui.label("Live count").classes(
                                "text-xl font-semibold"
                            )
                            ui.label("Updates as votes are recorded").classes(
                                "text-sm text-slate-500"
                            )
                        ui.button(
                            "Export CSV",
                            icon="download",
                            on_click=self._export_csv,
                        ).props("unelevated color=primary")
                    self.total_label = ui.label("0 votes").classes(
                        "text-3xl font-bold text-blue-700"
                    )
                    self.ballot_total_label = ui.label("0 ballots").classes(
                        "text-sm font-semibold text-slate-600"
                    )
                    self.ballot_outcomes_label = ui.label(
                        "White: 0 · Invalid: 0"
                    ).classes("text-sm text-slate-600")
                    self.tally = ui.column().classes("w-full gap-2")
                    ui.separator()
                    ui.button(
                        "Delete previous entry",
                        icon="undo",
                        on_click=self._ask_delete_last,
                    ).props("flat color=negative").classes("self-start")

            self.status_label = ui.label("Ready to count votes.").classes(
                "w-full text-sm text-slate-500"
            )

        with (
            ui.dialog() as self.delete_dialog,
            ui.card().classes("w-96 max-w-full p-5"),
        ):
            ui.label("Delete previous entry?").classes("text-lg font-semibold")
            self.delete_prompt = ui.label().classes("text-slate-700")
            with ui.row().classes("w-full justify-end gap-2"):
                ui.button("Cancel", on_click=self.delete_dialog.close).props(
                    "flat"
                )
                ui.button(
                    "Delete entry",
                    on_click=self._confirm_delete_last,
                ).props("unelevated color=negative")

        with (
            ui.dialog() as self.ballot_outcome_dialog,
            ui.card().classes("w-96 max-w-full p-5"),
        ):
            ui.label("Discard ballot selections?").classes(
                "text-lg font-semibold"
            )
            self.ballot_outcome_prompt = ui.label().classes("text-slate-700")
            with ui.row().classes("w-full justify-end gap-2"):
                ui.button(
                    "Cancel", on_click=self.ballot_outcome_dialog.close
                ).props("flat")
                ui.button(
                    "Mark ballot",
                    on_click=self._confirm_ballot_outcome,
                ).props("unelevated color=negative")

        with (
            ui.dialog() as self.remove_previous_ballot_dialog,
            ui.card().classes("w-96 max-w-full p-5"),
        ):
            ui.label("Remove previous ballot?").classes("text-lg font-semibold")
            self.remove_previous_ballot_prompt = ui.label().classes(
                "text-slate-700"
            )
            with ui.row().classes("w-full justify-end gap-2"):
                ui.button(
                    "Cancel", on_click=self.remove_previous_ballot_dialog.close
                ).props("flat")
                ui.button(
                    "Remove ballot",
                    on_click=self._confirm_remove_previous_ballot,
                ).props("unelevated color=negative")

        with (
            ui.dialog() as self.finish_dialog,
            ui.card().classes("w-96 max-w-full p-5"),
        ):
            ui.label("Are you sure you want to finish this count?").classes(
                "text-lg font-semibold"
            )
            ui.label("Are the counts finalized?").classes("text-slate-700")
            with ui.row().classes("w-full justify-end gap-2"):
                ui.button("Cancel", on_click=self.finish_dialog.close).props(
                    "flat"
                )
                ui.button(
                    "Yes, finalized",
                    on_click=self._export_final_csv,
                ).props("unelevated color=positive")
                ui.button(
                    "No, save partial",
                    on_click=self._export_partial_csv,
                ).props("unelevated color=primary")

        self._load_initial_candidates()
        self._render_suggestions()
        self._render_ballot_review()
        self._render_tally()

    async def _handle_upload(self, event: events.UploadEventArguments) -> None:
        try:
            text = (await event.file.read()).decode("utf-8-sig")
            candidates = parse_candidates(text)
        except (UnicodeError, ValueError) as error:
            self.status_label.set_text(
                f"Could not load candidate list: {error}"
            )
            return

        if sum(self.session.counts.values()) or self.session.ballot_count:
            with ui.dialog() as confirm_dialog, ui.card().classes("p-5"):
                ui.label(
                    "Loading a new list will clear the current session totals."
                )
                with ui.row().classes("w-full justify-end gap-2"):
                    ui.button("Cancel", on_click=confirm_dialog.close).props(
                        "flat"
                    )
                    ui.button(
                        "Replace list",
                        on_click=lambda: self._replace_candidates(
                            candidates, event.file.name, confirm_dialog
                        ),
                    ).props("unelevated color=primary")
            confirm_dialog.open()
            return

        self._replace_candidates(candidates, event.file.name)

    def _replace_candidates(
        self,
        candidates: list[str],
        source_name: str,
        dialog: ui.dialog | None = None,
    ) -> None:
        if dialog:
            dialog.close()
        self.candidates = candidates
        self.session = VoteSession(candidates, self.max_votes_per_ballot)
        self.partial_warning.set_visibility(False)
        self.selected_candidate = None
        self.selected_candidates = []
        self.pending_delete = None
        self.search_input.set_value("")
        self._render_suggestions()
        self._render_ballot_review()
        self._render_tally()
        self.status_label.set_text(
            f"Loaded {len(candidates)} candidates from {source_name}."
        )

    async def _handle_partial_upload(
        self, event: events.UploadEventArguments
    ) -> None:
        try:
            text = (await event.file.read()).decode("utf-8-sig")
            counts, ballot_counts, has_ballot_metadata = (
                _parse_partial_counts_data(text)
            )
        except (UnicodeError, ValueError) as error:
            message = f"Could not resume partial count: {error}"
            self.status_label.set_text(message)
            ui.notify(message, type="negative")
            return

        if sum(self.session.counts.values()) or self.session.ballot_count:
            with ui.dialog() as confirm_dialog, ui.card().classes("p-5"):
                ui.label(
                    "Resuming this file will replace the current session totals."
                )
                with ui.row().classes("w-full justify-end gap-2"):
                    ui.button("Cancel", on_click=confirm_dialog.close).props(
                        "flat"
                    )
                    ui.button(
                        "Resume count",
                        on_click=lambda: self._replace_partial_counts(
                            counts,
                            ballot_counts,
                            has_ballot_metadata,
                            event.file.name,
                            confirm_dialog,
                        ),
                    ).props("unelevated color=primary")
            confirm_dialog.open()
            return

        self._replace_partial_counts(
            counts,
            ballot_counts,
            has_ballot_metadata,
            event.file.name,
        )

    def _replace_partial_counts(
        self,
        counts: dict[str, int],
        ballot_counts: dict[str, int],
        has_ballot_metadata: bool,
        source_name: str,
        dialog: ui.dialog | None = None,
    ) -> None:
        if dialog:
            dialog.close()
        self.candidates = list(counts)
        self.session = VoteSession(
            self.candidates, self.max_votes_per_ballot, ballot_counts
        )
        self.session.counts.update(counts)
        self.selected_candidate = None
        self.selected_candidates = []
        self.pending_delete = None
        self.search_input.set_value("")
        ballot_notice = (
            "ballot totals were restored."
            if has_ballot_metadata
            else "this file does not include ballot totals."
        )
        self.partial_warning.set_text(
            f"WARNING: Resumed partial counts from {source_name}. "
            "Previously recorded votes cannot be individually undone, and "
            f"{ballot_notice}"
        )
        self.partial_warning.set_visibility(True)
        self._render_suggestions()
        self._render_ballot_review()
        self._render_tally()
        total = sum(counts.values())
        self.status_label.set_text(
            f"Resumed {total} {'vote' if total == 1 else 'votes'} from {source_name}."
        )

    def _load_initial_candidates(self) -> None:
        path = Path(__file__).with_name("candidates.txt")
        if not path.is_file():
            return
        try:
            self.candidates = read_candidates(path)
        except (OSError, UnicodeError, ValueError) as error:
            self.status_label.set_text(f"Could not load {path.name}: {error}")
            return
        self.session = VoteSession(self.candidates, self.max_votes_per_ballot)

    def _update_matches(self, event: events.ValueChangeEventArguments) -> None:
        query = (event.value or "").strip().casefold()
        matches = (
            [
                name
                for name in self.candidates
                if name.casefold().startswith(query)
            ]
            if query
            else []
        )
        exact = next(
            (name for name in matches if name.casefold() == query), None
        )
        if exact:
            self.selected_candidate = exact
        elif self.selected_candidate not in matches:
            self.selected_candidate = matches[0] if len(matches) == 1 else None
        self._render_suggestions(matches)
        self._render_ballot_review()

    def _render_suggestions(self, matches: list[str] | None = None) -> None:
        query = (self.search_input.value or "").strip().casefold()
        if matches is None:
            matches = (
                [
                    name
                    for name in self.candidates
                    if name.casefold().startswith(query)
                ]
                if query
                else []
            )
        self.suggestions.clear()
        if not matches:
            if query:
                with self.suggestions:
                    ui.label("No matching candidates.").classes(
                        "text-sm text-slate-500"
                    )
            elif not self.candidates:
                with self.suggestions:
                    ui.label(
                        "Load a .txt file with one candidate per line to begin."
                    ).classes("text-sm text-slate-500")
            return
        with self.suggestions:
            ui.label("Suggestions").classes(
                "text-xs font-semibold uppercase text-slate-500"
            )
            with ui.row().classes("w-full flex-wrap gap-2"):
                for candidate in matches:
                    ui.button(
                        candidate,
                        on_click=lambda name=candidate: self._select_candidate(
                            name
                        ),
                    ).props("outline").classes("rounded-lg")

    def _select_candidate(self, candidate: str) -> None:
        if (
            len(self.session.current_ballot) + len(self.selected_candidates)
            >= self.max_votes_per_ballot
        ):
            self.status_label.set_text(
                "Ballot limit reached. Approve this ballot to continue."
            )
            return
        self.selected_candidates.append(candidate)
        self.selected_candidate = None
        self.search_input.set_value("")
        self._render_suggestions()
        self._render_ballot_review()
        self._render_tally()

    def _render_ballot_review(self) -> None:
        self.ballot_preview.clear()
        with self.ballot_preview:
            if not self.selected_candidates and self.selected_candidate is None:
                ui.label("No candidates selected yet.").classes(
                    "text-sm text-slate-500"
                )
            for index, candidate in enumerate(self.selected_candidates):
                with ui.row().classes(
                    "w-full items-center justify-between rounded-lg bg-white px-3 py-2"
                ):
                    ui.label(candidate).classes("font-medium")
                    ui.button(
                        icon="close",
                        on_click=lambda i=index: (
                            self._remove_selected_candidate(i)
                        ),
                    ).props("flat round dense").tooltip("Remove candidate")
            if self.selected_candidate:
                with ui.row().classes(
                    "w-full items-center justify-between rounded-lg border border-dashed border-blue-300 px-3 py-2"
                ):
                    ui.label(self.selected_candidate).classes(
                        "font-medium text-blue-700"
                    )
                    ui.button(
                        "Add",
                        icon="add",
                        on_click=self._add_selected_candidate,
                    ).props("outline dense")

        self.confirmation.clear()
        with self.confirmation:
            total_selected = len(self.session.current_ballot) + len(
                self.selected_candidates
            )
            if total_selected >= self.max_votes_per_ballot:
                ui.label(
                    "Ballot limit reached. Approve this ballot to continue."
                ).classes("text-sm font-semibold text-amber-700")
            if self.selected_candidates:
                with ui.row().classes("w-full justify-end gap-2"):
                    ui.button(
                        "Clear ballot · Esc",
                        on_click=self._cancel_selection,
                    ).props("flat")
                    ui.button(
                        "Approve ballot",
                        icon="check",
                        on_click=self._record_vote,
                    ).props("unelevated color=positive")

    def _add_selected_candidate(self) -> None:
        candidate = self.selected_candidate
        if candidate is None:
            return
        if (
            len(self.session.current_ballot) + len(self.selected_candidates)
            >= self.max_votes_per_ballot
        ):
            self.status_label.set_text(
                "Ballot limit reached. Approve this ballot to continue."
            )
            return
        self.selected_candidates.append(candidate)
        self.selected_candidate = None
        self.search_input.set_value("")
        self._render_suggestions()
        self._render_ballot_review()
        self._render_tally()

    def _remove_selected_candidate(self, index: int) -> None:
        self.selected_candidates.pop(index)
        self._render_ballot_review()
        self._render_tally()

    def _record_vote(self) -> None:
        if not self.selected_candidates:
            return
        candidates = self.selected_candidates.copy()
        try:
            self.session.approve_ballot(candidates)
        except ValueError as error:
            self.status_label.set_text(str(error))
            return
        self.session.start_next_ballot()
        self.selected_candidates.clear()
        self.selected_candidate = None
        self.search_input.set_value("")
        self._render_suggestions()
        self._render_ballot_review()
        self._render_tally()
        self.status_label.set_text(
            f"Approved ballot with {len(candidates)} "
            f"{'vote' if len(candidates) == 1 else 'votes'}."
        )

    def _mark_ballot_outcome(self, outcome: str) -> None:
        if outcome not in {"white", "invalid"}:
            raise ValueError("Ballot outcome must be white or invalid.")
        if self.selected_candidates or self.selected_candidate:
            self.pending_ballot_outcome = outcome
            count = len(self.selected_candidates) + bool(
                self.selected_candidate
            )
            self.ballot_outcome_prompt.set_text(
                f"Marking this ballot {outcome} will discard "
                f"{count} selected candidate "
                f"{'vote' if count == 1 else 'votes'}."
            )
            self.ballot_outcome_dialog.open()
            return
        self._record_ballot_outcome(outcome)

    def _confirm_ballot_outcome(self) -> None:
        self.ballot_outcome_dialog.close()
        outcome = self.pending_ballot_outcome
        self.pending_ballot_outcome = None
        if outcome:
            self._record_ballot_outcome(outcome)

    def _record_ballot_outcome(self, outcome: str) -> None:
        discarded_selections = len(self.selected_candidates) + bool(
            self.selected_candidate
        )
        self.session.record_ballot_outcome(outcome)
        self.selected_candidates.clear()
        self.selected_candidate = None
        self.search_input.set_value("")
        self._render_suggestions()
        self._render_ballot_review()
        self._render_tally()
        message = f"Recorded a {outcome} ballot."
        if discarded_selections:
            message += (
                f" Discarded {discarded_selections} unapproved selections."
            )
        self.status_label.set_text(message)

    def _cancel_selection(self) -> None:
        self.selected_candidate = None
        self.selected_candidates.clear()
        self.search_input.set_value("")
        self._render_suggestions()
        self._render_ballot_review()
        self._render_tally()

    def _on_key(self, event: events.KeyEventArguments) -> None:
        if event.action != events.KeyboardAction.keydown:
            return
        if event.key == events.KeyboardKey.enter:
            if self.selected_candidate:
                self._add_selected_candidate()
            elif not (self.search_input.value or "").strip():
                self._record_vote()
        elif event.key == events.KeyboardKey.escape:
            self._cancel_selection()

    def _render_tally(self) -> None:
        total = sum(self.session.counts.values())
        self.total_label.set_text(
            f"{total} {'vote' if total == 1 else 'votes'}"
        )
        ballot_count = self.session.ballot_count
        self.ballot_total_label.set_text(
            f"{ballot_count} {'ballot' if ballot_count == 1 else 'ballots'}"
        )
        self.ballot_outcomes_label.set_text(
            f"White: {self.session.white_ballots} · "
            f"Invalid: {self.session.invalid_ballots}"
        )
        self.current_ballot_label.set_text(
            f"Selected for ballot: "
            f"{len(self.selected_candidates) + len(self.session.current_ballot)} / "
            f"{self.max_votes_per_ballot} votes"
        )
        self._render_previous_ballot()
        self.tally.clear()
        with self.tally:
            if not self.session.counts:
                ui.label("No candidates loaded yet.").classes(
                    "text-sm text-slate-500"
                )
                return
            for candidate, count in self.session.counts.items():
                with ui.row().classes(
                    "candidate-option w-full items-center justify-between px-3 py-2"
                ):
                    ui.button(
                        candidate,
                        on_click=lambda name=candidate: self._select_candidate(
                            name
                        ),
                    ).props("flat no-caps").classes("text-left")
                    ui.label(str(count)).classes(
                        "min-w-10 rounded-full bg-blue-50 px-3 py-1 text-center "
                        "font-semibold text-blue-700"
                    )

    def _render_previous_ballot(self) -> None:
        previous_ballot = self.session.previous_ballot
        self.previous_ballot_preview.clear()
        with self.previous_ballot_preview:
            if previous_ballot is None:
                ui.label("No approved ballot yet.").classes(
                    "text-sm text-slate-500"
                )
            else:
                for candidate in previous_ballot:
                    with ui.row().classes(
                        "w-full items-center rounded-lg bg-white px-3 py-2"
                    ):
                        ui.icon("check").classes("text-green-700")
                        ui.label(candidate).classes("font-medium")
        self.remove_previous_ballot_button.set_visibility(
            previous_ballot is not None
        )

    def _ask_remove_previous_ballot(self) -> None:
        previous_ballot = self.session.previous_ballot
        if previous_ballot is None:
            return
        vote_count = len(previous_ballot)
        self.remove_previous_ballot_prompt.set_text(
            f"Remove this ballot and subtract its {vote_count} "
            f"approved {'vote' if vote_count == 1 else 'votes'} from the tally?"
        )
        self.remove_previous_ballot_dialog.open()

    def _confirm_remove_previous_ballot(self) -> None:
        self.remove_previous_ballot_dialog.close()
        removed_candidates = self.session.remove_previous_ballot()
        if removed_candidates is None:
            return
        self._render_tally()
        vote_count = len(removed_candidates)
        self.status_label.set_text(
            f"Removed previous ballot with {vote_count} "
            f"{'vote' if vote_count == 1 else 'votes'}."
        )

    def _ask_delete_last(self) -> None:
        entry = self.session.last_entry
        if entry is None:
            self.status_label.set_text("There is no previous entry to delete.")
            return
        self.pending_delete = entry
        kind, value = entry
        description = (
            f"vote for {value}" if kind == "vote" else f"{value} ballot"
        )
        self.delete_prompt.set_text(
            f"Are you sure you want to delete last {description}?"
        )
        self.delete_dialog.open()

    def _confirm_delete_last(self) -> None:
        self.delete_dialog.close()
        if self.pending_delete is None:
            return
        if self.session.last_entry != self.pending_delete:
            self.pending_delete = None
            return
        kind, value = self.session.undo_last_entry() or ("", "")
        self.pending_delete = None
        if kind:
            self._render_tally()
            if kind == "vote":
                self.status_label.set_text(
                    f"Last vote for {value} was deleted."
                )
            else:
                self.status_label.set_text(f"Last {value} ballot was deleted.")

    def _export_csv(self) -> None:
        self._export_final_csv()

    def _export_final_csv(self) -> None:
        self.finish_dialog.close()
        content = export_counts(
            self.session.counts, self.session.ballot_counts
        ).encode("utf-8")
        timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        ui.download(
            content,
            filename=f"final-vote-counts-{timestamp}.csv",
            media_type="text/csv",
        )

    def _export_partial_csv(self) -> None:
        self.finish_dialog.close()
        content = export_partial_counts(
            self.session.counts, self.session.ballot_counts
        ).encode("utf-8")
        timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        ui.download(
            content,
            filename=f"partial-vote-counts-{timestamp}.csv",
            media_type="text/csv",
        )


def index(
    max_votes_per_ballot: int = DEFAULT_MAX_VOTES_PER_BALLOT,
) -> None:
    VoteCounterPage(max_votes_per_ballot)


def main() -> None:
    parser = argparse.ArgumentParser(description="Polling station vote counter")
    parser.add_argument(
        "--max-votes-per-ballot",
        type=int,
        default=DEFAULT_MAX_VOTES_PER_BALLOT,
        metavar="N",
        help=(
            "maximum number of votes allowed on each ballot "
            f"(default: {DEFAULT_MAX_VOTES_PER_BALLOT})"
        ),
    )
    args = parser.parse_args()
    if args.max_votes_per_ballot < 1:
        parser.error("--max-votes-per-ballot must be a positive integer")
    ui.run(
        lambda: index(args.max_votes_per_ballot),
        title="Polling Station Vote Counter",
        host="127.0.0.1",
        port=native.find_open_port(),
        show=True,
        reload=False,
    )


if __name__ == "__main__":
    multiprocessing.freeze_support()
    main()
