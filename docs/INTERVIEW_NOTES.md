# Interview notes: taskpilot-ai

My notes for explaining the project: what each part does, why it is built that way, what
I'd change, and the questions I expect.

## The one-minute version

taskpilot takes a request like "Email the Q3 sales summary to Priya" and runs it against
mail, drive, sheets and calendar tools. The parser turns the sentence into a typed task
spec. The planner turns that into a graph of tool calls. The executor runs the graph, and
anything that sends, deletes, shares or invites stops for a person's approval, with a
preview of exactly what will happen. Transient failures are retried, and idempotency keys
stop a retry from doing an action twice. Every event goes into a hash-chained audit log.
The services are mocks over a JSON workspace, so it runs offline, and an evaluation script
measures the parser, the approval gate, retries and duplicate prevention.

The problem it's about: an assistant that acts on your behalf is only useful if you can
trust what it does. Most of the code is about that trust: typed inputs, checked plans,
approval before outward actions, safe retries, and a record you can verify.

## Architecture decisions

### Typed task spec between the language and the plan

The parser's only job is to produce one of six Pydantic models (`SendReport`,
`ScheduleMeeting`, ...). Nothing downstream sees the original sentence. That boundary
means:

- The parser can be replaced (rules today, an LLM later) without touching the planner or
  executor, as long as the replacement produces the same models.
- Missing information is caught early. `CleanupEmails.sender` is required, so "delete all
  my emails" is refused at parse time and never becomes a plan.
- `extra="forbid"` on every model means a field the code doesn't know is an error, not
  something silently ignored.

### Rule-based parser, no LLM

The brief was to run without API keys. Rules also make the behaviour testable and
deterministic: the 42 labelled goals give the same score every time. The cost is coverage:
three of my own phrasings are missed and anything outside six task types is refused. I
kept those three as visible known misses in the tests instead of adding a special-case
rule for each. That would have pushed the score to 100% on a set I wrote myself, which
would mean nothing.

### Plans as data, checked twice

A plan is a list of steps with `depends_on` and arguments that can reference earlier
outputs (`${find_sheet.best.id}`). It is checked in two places:

1. The `Plan` model validator, on structure: no duplicate ids, no unknown dependencies,
   no cycles (Kahn's algorithm in `levels()`), and every reference points to a step that is
   actually an ancestor. The last check matters: a step could otherwise read an output
   that doesn't exist yet just because of list order.
2. `check_against_tools`, on content: every tool exists, no unknown argument names,
   required arguments present.

Because plans are data, `plan --json` can be saved, edited by hand and run with
`--plan-file`, and an edited plan goes through the same checks. A test edits a plan to
call a tool that doesn't exist and confirms it is refused before anything runs.

### Templates, not search, for planning

Each task type has a fixed template. A general planner (search, or an LLM writing plans)
could handle more requests, but templates guarantee that every plan is one I've reviewed
and tested. With an LLM planner, I'd keep the same validation as the gate: the model's
plan would have to pass the `Plan` validator and the tool check, and anything gated would
still need approval.

### Approval comes from MCP annotations

Tools carry the four MCP hints (`readOnlyHint`, `destructiveHint`, `idempotentHint`,
`openWorldHint`). The rule is: needs approval if not read-only and (destructive or
open-world). So:

- `send_email`, `share_file`, `create_event` reach people outside, so they're gated.
- `delete_emails` is destructive, so it's gated.
- `draft_email`, `append_rows`, `mark_read` change only my own workspace, so they aren't.

Deriving it from annotations instead of a hand-kept list means a new tool is classified
when it is defined. The MCP spec says clients shouldn't trust annotations from untrusted
servers; here the tools and annotations are in the same codebase, so they are trusted. If
the tools came from a third-party MCP server, I'd gate every non-read-only tool regardless
of hints.

### Preview, not raw arguments

The first version asked "approve `gmail.send_email` with `draft_id: draft-1`?". That's
useless to a person. Tools can now define a `preview` that reads state and describes the
effect: the email's recipients, subject and body; the date, sender and subject of each
email to be deleted; the file name and the people it will be shared with. The audit log
stores the preview and a SHA-256 of the arguments next to the decision.

### Retries and idempotency keys

Errors come in two classes: `ToolError` (bad input, not found) is never retried, and
`TransientToolError` (timeouts, lost replies) is retried with exponential backoff up to
`max_attempts`.

Retrying a write is dangerous when the first attempt did the work but the reply was lost.
Each write gets the key `"{run_id}:{step_id}"`. The tool layer stores the first result
under a hash of (tool, key), and a repeat call with the same key returns it without
running the handler. That's how idempotency keys work in payment-style APIs: the server
remembers. The key is per run, so running the same goal again is a new request and does
the work again, which is what a person would expect.

The evaluation shows why this matters. With 30% lost replies and retries on, 20% of
successful runs repeated an action without keys and none did with them. Emails were never
duplicated even without keys, because sending works on a draft id and a draft is sent
once. That's the other way to get idempotency: design the operation around a natural key.

### Failure isolation

When a step fails or is rejected, only steps that depend on it are skipped. In the
meeting follow-up plan, finding the meeting and finding the notes are independent, so if
the notes doc is missing, the meeting search still runs and the run record shows exactly
which branch failed. There's a test for this.

### Hash-chained audit log

Each JSONL entry holds the previous entry's hash and its own hash over a canonical
encoding (sorted keys, no whitespace). `verify` checks sequence numbers, links and hashes,
so an edited, deleted or reordered entry is reported with its position. It is
tamper-evident, not tamper-proof: someone who rewrites the whole file and recomputes every
hash would get through. Publishing or storing the last hash elsewhere fixes that. Long
strings are cut to 300 characters so the log stays readable; the argument hash still ties
the decision to the exact arguments.

### Mock services with real behaviour

The mocks keep state in one JSON file and save it atomically (write a temp file, then
replace). They behave the way the real services do where it matters for the design:
deleting moves to trash, a draft is sent once, sharing is per address and role, and the
free-slot search skips busy times, weekends and the past. Contact lookup refuses to guess
between two people with the same first name. The clock is fixed in the fixture, so "next
week" always means the same dates in tests.

## Each module in about two minutes

**`models.py`.** The data at every stage. Six task-spec models joined into one
discriminated union on `intent`, so Pydantic picks the right model from a dict. `Step` has
an id pattern, a tool name, arguments, dependencies and `max_attempts`. `Plan` validates
the graph: duplicates, unknown or self dependencies, cycles via Kahn's algorithm, and
references that must point to ancestors. `levels()` returns the steps grouped by level;
steps in the same level don't depend on each other. `StepResult` and `RunRecord` are what
a run produces and what gets saved.

**`parser.py`.** Whitespace is normalised and polite openers ("can you", "please") are
removed first. Then trigger words pick the task type, in an order that settles overlaps:
"send the notes ... to everyone who attended" is a follow-up, not a report. Each type has
regexes for its slots: people lists split on commas and "and", durations ("half an hour",
"1.5 hours"), dates ("next week", "on Friday", "12 March", ISO dates), and ages ("older
than 2 weeks"). Phrases end at sentence punctuation followed by a space or the end of the
text, so the dots inside an email address don't cut it short; that was a real bug. A
missing slot raises `ParseError` with what to say instead.

**`planner.py`.** One template per task type. Names become `contacts.lookup` steps;
addresses pass straight through. `date_window` turns `when` into an inclusive date range
relative to the workspace clock and refuses dates in the past or dates that don't exist
(30 February). The drafted email is signed with the owner's first name.
`check_against_tools` compares each step with the tool's Pydantic input model.

**`tools/`.** `base.py` defines `Tool` (name, title, description, input model, handler,
annotations, optional preview), the approval rule, the MCP-shaped `schema()`, argument
validation, and the idempotency-key store. The service modules (`gmail.py`, `drive.py`,
`calendar.py`, `local.py`) are handlers over the `Workspace` model. `default_registry()`
puts the 15 tools together.

**`executor.py`.** For each level, for each step:
1. Skip it if a dependency didn't succeed.
2. Resolve references. A string that is only a reference keeps the value's type, so a list
   of ids stays a list; a reference inside text is turned into text.
3. Build the preview, which also validates the arguments.
4. Ask for approval if the tool is gated.
5. Call the tool with retries.

Approval is asked once per step, before the retry loop, so a retry never asks again or
acts without approval. The fault injector fails a given share of calls, either before the
call or after it (a lost reply), from a seeded generator.

**`audit.py`.** `AuditLog.record` builds an entry, links it to the previous hash, hashes it
and appends it to the file. `verify` walks the chain. `fingerprint` hashes arguments for the
approval record.

**`cli.py`.** Typer commands: `plan`, `run`, `history`, `show`, `verify`, `state`, `reset`,
`tools`, `examples`. The terminal approver prints the preview in a panel and asks
"Go ahead? [y/N]". End of input counts as "no", so a piped or scripted run can never
approve by accident. Exit codes are 0 for success, 1 for a failed or rejected run, and 2
for input the CLI can't act on.

**`scripts/evaluate.py`.** It measures:
- parser accuracy per intent;
- whether plans pass the schema check, and how auto-approved runs end;
- that a deny-all approver causes zero outward effects;
- run success at 30% injected failures, with and without retries;
- duplicate actions under lost replies, with and without keys.

## Things that changed while building it

These are real fixes, from bugs I found by running it:

- **Fault rate.** `--flaky 0.3` gave each call one chance to fail before and another after,
  so about half of all calls failed. The injector now draws once per call and then picks
  when to fail. A test checks that the observed rate is close to the setting.
- **Email addresses in the parser.** "sara@harborline.example" was cut to
  "sara@harborline" because a "." ended the phrase. Phrases now end only at punctuation
  followed by a space or the end of the text.
- **Polite openers.** "Can you send the Q4 sales report to Dev" gave the topic "Can you
  send the Q4 sales". Openers are now removed before matching.
- **Generic meeting names.** "Send meeting notes to everyone" was parsed as a meeting named
  "meeting". Generic words are now refused with a question about which meeting.
- **Approval previews**, as described above: added after I saw a prompt that only showed a
  draft id.

## Trade-offs and what I'd do next

- **Sequential execution.** Levels are computed, but steps run one at a time. Running a
  level concurrently is simple with threads or asyncio. The harder part is keeping audit
  ordering and approval prompts sane when several gated steps are ready at once.
- **Real APIs.** Gmail and Calendar don't take idempotency keys. To retry a send safely,
  I'd put a client-generated id in a custom header (or the event's extended properties) and
  search for it before retrying.
- **Approval binding.** In a multi-user system, the draft could change between approval
  and send. I'd store the hash of the previewed content with the approval and re-check it
  just before the call.
- **Undo.** Trash, shares and events can be reversed, so each could declare a
  compensating action, and a failed run could offer to roll back what it did.
- **LLM parser.** It would sit behind the same task-spec models. The labelled goals become
  its regression test, and the rule parser stays as the fallback when the model's output
  fails validation.

## Likely questions

**Why not let an LLM plan and call tools directly?**
Because then the plan is unchecked and approvals depend on the model asking. Here the
model, if added, would only fill a typed spec or propose a plan; validation, approvals,
retries and logging stay in code that behaves the same every time.

**How do you prevent sending an email twice?**
Two layers. Sending works on a draft id and a draft is sent once (a natural key), and every
write carries a `run:step` idempotency key, so a retry returns the stored result. The
evaluation measures both: 0 repeated actions with keys, and no repeated emails even
without them.

**What happens when the user says no?**
The step is marked `rejected`, its dependents are skipped, independent steps still run,
and the run ends as `rejected`. The decision and who made it are in the audit log. Steps
that already ran (like saving a draft) are not undone.

**How is the approval rule decided?**
From the MCP annotations: not read-only and (destructive or open-world). A test pins the
exact set of gated tools, so changing an annotation that would ungate a tool fails CI.

**Why Kahn's algorithm?**
It detects cycles and produces levels at the same time: each level is the set of steps
whose dependencies are all done. That's both the run order and the information you need
to run things in parallel.

**What does your 93% parser accuracy mean?**
That the rules handle 39 of 42 goals I wrote, with every field matching, including 10
that must be refused. It isn't a measure of real-world coverage; a set written by other
people would be the honest test.

**What would break first with real users?**
Phrasing. People write requests the six templates don't cover, and ambiguous names.
Ambiguity is handled (two Sams is an error, not a guess); coverage isn't, which is why
the LLM parser is first on the roadmap.

**How do you know the audit log wasn't changed?**
`taskpilot verify` recomputes the chain. Tests edit an entry's data, delete an entry, and
delete and renumber entries; all three are detected. A full rewrite with recomputed hashes
isn't, unless the last hash is stored elsewhere.

**Why Typer and Rich?**
Typer builds the CLI from type hints, which matches the rest of the code, and its test
runner lets the CLI tests feed answers to the approval prompt. Rich gives tables and the
approval panel without hand-formatting.
