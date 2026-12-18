# fake-reparo

A stand-in for [Reparo](https://reparo.tunixr.com) on localhost, for testing any Bridge. It plays a
hand-written Recovery script over the real robot contract, checks every payload against Reparo's
schema (contract version 3) and every screenshot reply, and records what the robot sent.

Python 3.13+. Install it from a pinned commit. Without access to this repo's private skills submodule
(in CI, say), first set the environment variables in the [Bridge's README](../../README.md#install):

```bash
uv add "fake-reparo @ git+https://github.com/TunixR/PlaywrightReparoBridge@<commit>#subdirectory=packages/fake-reparo"
```

```python
from fake_reparo import Act, Continue, FakeReparo


async def test_a_moved_button_is_recovered() -> None:
    script = [
        Act("left_single", [640, 360]),
        Continue("read_status", []),  # resume at Task read_status, no loop pass
    ]
    async with FakeReparo(script, expected_size=(1280, 720)) as reparo:
        await run_the_robot(base_url=reparo.url, robot_key=reparo.robot_key)

    assert reparo.reports[0].body == {"success": True}
```

On the eval endpoint it accepts only `reparo.agent_id` and plays the same script.

## Script steps

| Step | FakeReparo sends |
|---|---|
| `Observe()` | A screenshot request |
| `Act(action_type, target, **inputs)` | A screenshot request, then a Recovery action. `target` is a literal `[x, y]` or a `DeferredPoint`; for example `Act("type", content="hello")` |
| `Continue(task_id, loop_iteration, variables=None, process_finished=False)` | Reparo's answer: continue at that Task and loop pass (`continue_from_task_id`). `variables=None` echoes the payload's Variables |
| `Fail(reason)` | A failed Recovery |
| `SendError(code)` / `SendRaw(frame)` | An `error` frame / any frame as-is |
| `Silence(seconds)` / `Close()` | Nothing for a while / closes the socket |

## Records and checks

Records: `reparo.payloads`, `reparo.replies` (screenshots as `bytes`), `reparo.aborts`,
`reparo.reports`, plus `reparo.script_exhausted` and `reparo.problems`.

A screenshot reply must be one binary JPEG, within 15 s, at `expected_size` if given. A reply that
isn't, or a broken script, goes to `reparo.problems` and raises `FakeReparoError` when the
`async with` ends.

## Adding what your Bridge knows

Subclass `FakeReparo` when the test can see the robot's screen: override `screenshot_size()` for a
size that changes while the script plays, and `locate(target)` for your own `DeferredPoint` targets.
The Playwright Bridge's
[`testing/_page.py`](../../src/reparo_playwright_bridge/testing/_page.py) does both.
