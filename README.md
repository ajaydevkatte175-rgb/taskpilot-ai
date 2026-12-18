# taskpilot-ai

[![ci](https://github.com/ajaydevkatte175-rgb/taskpilot-ai/actions/workflows/ci.yml/badge.svg)](https://github.com/ajaydevkatte175-rgb/taskpilot-ai/actions/workflows/ci.yml)

Turn a plain-English request like *"Email the Q3 sales summary to Priya"* into a checked
plan of tool calls across mail, drive, sheets and calendar, then run it. Nothing is sent,
deleted, shared or put on someone's calendar until a person has seen exactly what will
happen and said yes.

The services are local mocks with a sample workspace, so everything runs offline with no
accounts or API keys. The point of the project is the part between the request and the
side effects: typed task specs, a dependency graph, an approval gate, retries that don't
repeat actions, and an audit log you can check for tampering.

![Approving an email before it is sent](docs/img/approve.png)

## Quickstart

Needs [uv](https://docs.astral.sh/uv/getting-started/installation/) (it installs Python 3.12 if you don't have it).

```bash
git clone https://github.com/ajaydevkatte175-rgb/taskpilot-ai.git
cd taskpilot-ai
uv sync
uv run taskpilot run "Email the Q3 sales summary to Priya"
```

The run stops before sending and shows you the email. Answer `y` to send it, or anything
else to stop. Other things to try:

```bash
uv run taskpilot examples                    # goals the parser understands
uv run taskpilot plan "Schedule a 30 minute meeting with Rahul next week"
uv run taskpilot run --deny "Delete Design Weekly newsletters older than 30 days"
uv run taskpilot run --yes --flaky 0.3 "Share the onboarding guide with sara@harborline.example"
uv run taskpilot history
uv run taskpilot show last                   # every step, its attempts and who approved it
uv run taskpilot verify last                 # check the audit log's hash chain
uv run taskpilot state                       # what the mock mailbox and calendar look like now
uv run taskpilot reset --all                 # back to the starting workspace
```

State is kept in `.taskpilot/` in the current folder (`--state-dir` or `TASKPILOT_STATE_DIR` to
change it).

## How it works

```mermaid
flowchart LR
    goal["goal (plain English)"] --> parser["parser<br/>rules → TaskSpec"]
    parser --> planner["planner<br/>TaskSpec → Plan (DAG)"]
    planner --> check{"checked against<br/>tool schemas"}
    check --> exec["executor"]
    exec --> gate{"approval gate<br/>send / delete / share / invite"}
    gate -- yes --> tools["mock tools<br/>Gmail · Drive · Sheets · Calendar"]
    gate -- no --> skip["step rejected,<br/>dependents skipped"]
    exec -- reads and internal writes --> tools
    tools --> ws[("workspace.json")]
    exec --> audit[("audit log<br/>hash-chained JSONL")]
    exec --> runs[("run records")]
```

1. **Parser** (`parser.py`). Rules turn the goal into one of six Pydantic task specs:
   email a sheet summary, schedule a meeting, log emails into a sheet, delete a sender's
   emails, share a file, send meeting notes to attendees. If something the plan needs is
   missing, it says what instead of guessing ("Delete emails from whom? I only delete
   emails from a named sender, never across the whole inbox.").
2. **Planner** (`planner.py`). A template per task type builds a `Plan`: steps with tool
   names, arguments and dependencies. Later steps use earlier results through references
   such as `${find_sheet.best.id}`. The `Plan` model rejects duplicate ids, unknown
   dependencies, cycles, and references to steps that aren't ancestors. Every plan, whether
   it comes from the planner or a hand-edited JSON file, is checked against the tools'
   input schemas before anything runs.
3. **Executor** (`executor.py`). Runs steps in dependency order and fills in references.
   - **Approvals.** Before a gated step it shows a readable preview (the email itself, the
     list of messages to delete, the file and people) and waits for a decision.
   - **Failures.** A failed or rejected step skips only the steps that depend on it.
   - **Retries.** Transient errors are retried with backoff. Every write carries an
     idempotency key built from the run and step ids, so a retry after a lost reply returns
     the first result instead of doing the action twice.
4. **Audit log** (`audit.py`). Every event (approval requested, granted or refused, each
   attempt, each result) is a JSON line that includes the hash of the line before it.
   `verify` finds the first entry that was edited, removed or reordered.

![A plan: independent steps share a level](docs/img/plan.png)

### Tools and the approval rule

Tool definitions follow the [MCP](https://modelcontextprotocol.io/) tool shape (`name`,
`title`, `description`, `inputSchema`, `annotations`), so `taskpilot tools --json` prints
definitions an MCP server could serve. Approval comes from the annotations: **a tool that
changes something and is either destructive or reaches people outside the workspace needs
approval.** Drafting an email or appending a row doesn't; sending, deleting, sharing and
inviting do.

| tool | what it does | changes data | needs approval |
|---|---|---|---|
| `gmail.search_emails` | Find emails by sender, subject words, unread state and age. | | |
| `gmail.draft_email` | Save an email as a draft. Nothing is sent. | yes | |
| `gmail.send_email` | Send a saved draft to its recipients. | yes | **yes** |
| `gmail.delete_emails` | Move emails to the trash. | yes | **yes** |
| `gmail.mark_read` | Mark emails as read. | yes | |
| `drive.search_files` | Find docs or sheets whose name contains every word of the query. | | |
| `drive.read_doc` | Read the text of a doc. | | |
| `drive.share_file` | Give people access to a file as viewer, commenter or editor. | yes | **yes** |
| `sheets.read_rows` | Read the columns and rows of a sheet. | | |
| `sheets.append_rows` | Add rows to the end of a sheet. | yes | |
| `calendar.find_free_slot` | Find the earliest time in working hours with nothing on the calendar. | | |
| `calendar.create_event` | Add an event to the calendar and send invitations to the attendees. | yes | **yes** |
| `calendar.search_events` | Find calendar events by title. | | |
| `contacts.lookup` | Find a person's email address by name. | | |
| `report.summarise_rows` | Total a table's numeric column, broken down by its first column. | | |

The MCP spec says clients shouldn't trust annotations from servers they don't control.
Here the annotations are written alongside the tools, so they are trusted, and the gate is
enforced in the executor rather than left to the tools.

### Sample data

`src/taskpilot/data/workspace.json` is a small, made-up workspace for Meera Iyer at
"Bluepeak" (all addresses use the reserved `.example` domain). The clock is fixed at
Monday 2 March 2026, 09:00, so dates in plans are reproducible. It holds 7 contacts (two
are called Sam, so "Sam" alone is ambiguous), 9 emails, 6 files (two sales sheets, a vendor
invoice tracker, three docs) and 5 calendar events.

## Evaluation

`uv run python scripts/evaluate.py` measures everything below. It is deterministic (fixed
workspace, seeded faults) and CI runs it on every push; these are its numbers.

**Parser**, on 42 hand-labelled goals in `data/eval_goals.jsonl` (32 that should parse,
10 that should be refused). A goal counts as correct only if every field matches.

| expected | correct |
|---|---|
| cleanup_emails | 5/5 |
| log_emails | 4/5 |
| meeting_followup | 4/4 |
| refuse | 10/10 |
| schedule_meeting | 6/7 |
| send_report | 6/6 |
| share_file | 4/5 |
| **all** | **39/42 (93%)** |

The three misses are phrasings the rules don't cover: "Put a call with Sara in the
calendar for Thursday", "Record Sara's emails in the client feedback sheet" (possessive
sender) and "Give Rahul edit access to the budget review notes". The tests list them as
known misses, so a change that fixes one has to update the list. I wrote these goals
myself, so 93% says the rules cover my phrasings, not that they cover how other people
write.

**Plans and runs.** All 29 correctly parsed goals that should run produce plans that pass
the schema check. With auto-approve on a fresh workspace, 27 of 29 runs succeed. The
other two stop at the right place: there is no "newsletter log" sheet in the sample data,
and "sprint planning" is on the calendar for next week, not in the past.

**Approval gate.** With every approval refused, 0 of 29 runs sent, deleted, shared or
created anything.

**Retries**, with 30% of tool calls failing at random (50 seeds × the 6 example goals):

| | runs that succeeded |
|---|---|
| no retries (1 attempt) | 98/300 (33%) |
| retries (up to 3 attempts) | 266/300 (89%) |

**Idempotency keys.** Here 30% of calls do their work and then lose the reply, so the
executor retries something that already happened:

| | successful runs with a repeated action |
|---|---|
| without idempotency keys | 56/279 (20%): extra drafts 32, events 12, appended rows 12 |
| with idempotency keys | 0/279 |

Without keys no email was ever sent twice, because `send_email` works on a draft id and a
draft can only be sent once. Creating drafts, creating events and appending rows have no
such natural key, and those are where the duplicates came from.

![A run with injected faults, then history and verify](docs/img/faults.png)

## Development

```bash
uv run pytest -q                       # 137 tests
uv run ruff check . && uv run ruff format --check .
uv run python scripts/evaluate.py
```

CI runs lint, tests, the evaluation and a CLI smoke run on Ubuntu and Windows.

```
src/taskpilot/
  models.py      task specs, Plan (graph checks), run records
  parser.py      goal -> task spec
  planner.py     task spec -> plan, date handling, schema check
  executor.py    references, approvals, retries, idempotency, fault injection
  audit.py       hash-chained JSONL log
  store.py       state folder: workspace, runs, audit logs
  evalset.py     scoring the parser against the labelled goals
  cli.py         Typer CLI
  tools/         tool base class and the mock services
  data/          sample workspace
data/eval_goals.jsonl    labelled goals
scripts/evaluate.py      the numbers above
docs/INTERVIEW_NOTES.md  design decisions and trade-offs
```

## Limitations

- **Mock services only.** There are no real Gmail, Drive, Sheets or Calendar calls and no
  OAuth. The mocks are written to behave plausibly (a draft is sent once, deleting moves to
  trash), but the real APIs have their own errors, limits and quirks that aren't modelled.
- **Idempotency keys live in the mock's state.** That's how an API with idempotency-key
  support behaves. The Gmail and Calendar APIs don't take such keys, so real adapters would
  need another way to dedupe, such as looking for a message or event carrying a
  client-generated id before retrying.
- **The parser is a set of rules for six task types.** Anything else is refused, and some
  phrasings of supported tasks are missed (see above). It doesn't handle follow-up
  questions or corrections.
- **Steps run one at a time.** The plan marks which steps could run in parallel, but the
  executor doesn't use that.
- **Free-slot search only knows the owner's calendar.** It can't see attendees'
  availability, and times have no time zone.
- **No undo.** A rejected or failed run leaves its earlier steps done (for example a draft
  that was saved but not sent).
- **The audit log detects edits, not a full rewrite.** Someone who rewrites the whole file
  and recomputes every hash won't be caught. Keeping the latest hash somewhere else would
  close that gap.
- **The summary report totals the last all-numeric column**, grouped by the first column.
  That fits the sample sheets, not every spreadsheet.

## Roadmap

- An optional LLM parser that produces the same task specs, validated by the same Pydantic
  models, with the rule parser as the fallback and the labelled goals as its test set.
- Serve the tools over MCP.
- Real Google Workspace adapters with OAuth behind the same `Tool` interface.
- Run independent steps of a level concurrently.
- Undo for reversible steps (restore from trash, remove a share, cancel an event).
- Approvals outside the terminal (a link or a chat message), tied to the hash of the exact
  arguments that were shown.

## License

MIT
