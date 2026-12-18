# Idempotent reads and deliberate Variable writes

Two habits make a Process behave well when Reparo recovers it:

1. **Reads are idempotent.** Running a read Task again, on the same page, gives the same Variables
   and changes nothing on the page.
2. **Each Variable write comes from one deliberate read.** A Variable that holds a fact about the
   application is assigned from a read of that fact, in its own read Task, not computed from
   earlier Variables, accumulated, or picked up in passing by an action Task.

Both follow from two things the bridge does: what it puts in the **UI log** Reparo receives, and
how a **Continuation** resumes the run. Vocabulary is in home's
[GLOSSARY.md](https://github.com/TunixR/ReparoHome/blob/main/GLOSSARY.md), Playwright terms in
[this repo's](../../GLOSSARY.md).

## What Reparo sees: the UI log

Each Task performs one logged call, and each performance of it is one **Event** in the UI log:

- An **action Task** (`click`, `fill`, `select_option`, …) logs the action, its target, its input
  and the target's state just before and just after.
- A **read Task** (no action) logs one `read` entry built from its **last** read call
  (`inner_text`, `input_value`, `get_attribute`, …). A read puts the value it read in both states.
- Reads inside an action Task are not logged at all: the action is the Task's logged call.

When a UI failure hands the run to Reparo, the payload carries the UI log, the **Variables** as
the failing Event started, and the Process model. Reparo uses the read entries to tell where each
Variable came from, and to judge what the Variables should be once it has acted on the browser.

So a Variable is **explained** to Reparo only when a read entry shows its value:

```python
@p.task("Read the amount")
async def read_amount(ctx: TaskContext) -> None:
    ctx.vars["amount"] = int(await ctx.page.locator("#amount").inner_text())
    # UI log: read on "#amount", state "300". Reparo sees exactly where amount=300 came from.
```

Compare the ways a Variable ends up unexplained:

```python
# Two reads, two writes: only the last read is logged; `amount` has no entry.
@p.task("Read the request")
async def read_request(ctx: TaskContext) -> None:
    ctx.vars["amount"] = int(await ctx.page.locator("#amount").inner_text())
    ctx.vars["budget"] = int(await ctx.page.locator("#budget").inner_text())


# A read inside an action Task: the click is logged, the read isn't.
@p.task("Click Approve")
async def click_approve(ctx: TaskContext) -> None:
    await ctx.page.get_by_role("button", name="Approve").click()
    ctx.vars["budget"] = int(await ctx.page.locator("#budget").inner_text())


# Computed, not read: no entry shows the page ever said this.
@p.task("Click Approve")
async def click_approve(ctx: TaskContext) -> None:
    await ctx.page.get_by_role("button", name="Approve").click()
    ctx.vars["budget"] -= ctx.vars["amount"]
```

Reading two facts in one Task is sometimes a fair trade (fewer Tasks, and the facts sit side
by side on the page), but know that Reparo sees only the last one. The spending-approval
example makes that trade: its `read_request` reads `amount` and then `remaining_budget`, so
Reparo sees the budget read and not the amount. When the provenance of a Variable matters to
Reparo (it decides a branch, or Reparo may have to return it), give it its own read Task.

## How the run resumes: Continuation

Reparo ends a successful Recovery by naming the Task the run should continue from (its Task id
and loop pass), with the Variables it returns. The bridge then:

- starts from the Variables **as the failing Event started** (its start snapshot) and overrides
  them, key by key, with the keys Reparo returned; if you registered `@p.on_continuation`, the
  hook gets both, unmerged (`returned`, `local`), and its return value is used instead;
- runs from the named Task, which may be **the failing Event's Task** (retry), **an earlier
  Task** (re-run from there) or **a later one** (Reparo already did what lies in between).

Each of these is why the two habits matter.

### Retrying and re-running repeat your Tasks

When Reparo names the failing Event's Task or an earlier one, Tasks run a second time. A read Task
that changes something, or that depends on how many times it ran, then gives a different answer:

```python
# Not idempotent: re-running it double-counts.
@p.task("Read the amount")
async def read_amount(ctx: TaskContext) -> None:
    ctx.vars["total"] = ctx.vars.get("total", 0) + int(
        await ctx.page.locator("#amount").inner_text()
    )


# Not idempotent: the "read" changes the page (expands a panel), so a second run collapses it.
@p.task("Read the details")
async def read_details(ctx: TaskContext) -> None:
    await ctx.page.get_by_role("button", name="Details").click()  # an action, really
    ...
```

The Variables a re-run starts from are the failing Event's start snapshot, which already holds
what the earlier Tasks wrote. A read that **assigns** a value off the page (`vars[x] = <read>`)
gives the same result however often it runs. A read that **accumulates** (`+=`, `append`) or
derives a value from what the Variable held before does not. If something must change on the page
before you can read it, that is an action: make it its own Task.

### Skipping ahead relies on the page, not on your arithmetic

When Reparo names a later Task, it has done the skipped work itself, through the UI. Your
Process never ran the Tasks in between, so any Variable those Tasks would have **computed** is
stale, unless Reparo returned it. Reparo can only return Variables it can explain, which brings us
back to the UI log: if `budget` was read off the page in a read Task, Reparo knows what the page
shows and can return it; if `budget` was computed in Python, Reparo has nothing to go on.

The safest Variable is one the Process re-reads itself after the point it may resume at. The
spending-approval example never computes the budget: it reads it off each request, and
`read_final_budget` goes back to the list and reads it once more before the Completion check.
Its fake Recovery script continues at `read_final_budget`, so the check sees the real budget even
though Reparo, not the Process, approved and rejected the remaining requests.

## Checklist

- A read Task only reads. Anything that changes the page is an action and gets its own Task.
- Assign Variables from reads (`vars[x] = await ...`). Never accumulate across runs of a Task or
  derive a fact about the application from earlier Variables.
- One read Task per Variable that matters; remember only a Task's last read is logged.
- Don't read in action Tasks into Variables Reparo should understand.
- Re-read facts after the points the run may resume at, instead of carrying them forward.
- Keep Variables JSON-serialisable: they travel to Reparo and back.

The same reasoning, applied to the end of the run, gives
[Atomic Completion checks](completion-checks.md).
