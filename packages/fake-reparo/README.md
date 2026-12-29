# fake-reparo

A stand-in for [Reparo](https://reparo.tunixr.com) on localhost, for testing any Bridge. It plays a
hand-written Recovery script over the real robot contract, version 4. It refuses the payloads Reparo
refuses, checks every Observation, and records what the robot sent.

Python 3.13+. Install it from a pinned commit. Without access to this repo's private skills submodule
(in CI, say), first set the environment variables in the [Bridge's README](../../README.md#install):

```bash
uv add "fake-reparo @ git+https://github.com/TunixR/PlaywrightReparoBridge@<commit>#subdirectory=packages/fake-reparo"
```

```python
from fake_reparo import Act, Continue, FakeReparo


async def test_a_moved_button_is_recovered() -> None:
    script = [
        Act("click", point={"x": 640, "y": 360}),
        Continue("read_status", []),  # resume at Task read_status, no loop pass
    ]
    async with FakeReparo(script, expected_size=(1280, 720)) as reparo:
        await run_the_robot(base_url=reparo.url, robot_key=reparo.robot_key)

    assert reparo.reports[0].body == {"success": True}
```

## Script steps

| Step | FakeReparo sends |
|---|---|
| `Observe()` | An `observe`, and waits for the Observation |
| `Act(action_type, **inputs)` | An `observe`, then one of the robot's own Recovery actions, with inputs named as its definition names them. A Point is `{"x": 640, "y": 360}` or a `DeferredPoint` |
| `Continue(task_id, loop_iteration, variables=None, process_finished=False)` | Reparo's answer: continue at that Task and loop pass (`continue_from_task_id`). `variables=None` echoes the payload's Variables |
| `Fail(reason)` | A failed Recovery |
| `SendError(code)` / `SendRaw(frame)` | An `error` frame / any frame as-is, unchecked. The next step doesn't wait for the robot's answer: add a `Silence` |
| `Silence(seconds)` | No message for a while; the Pings go on |
| `Freeze(seconds)` | Nothing at all for a while: no Pings, and no Pongs to the robot's own |
| `Close()` | Closes the socket |

## Records

`reparo.payloads`, `reparo.observations` (each with its `text`, `media_type`, `image`, `size` and the
`seconds` it took), `reparo.replies` (every frame after the payload, images as `bytes`),
`reparo.aborts`, `reparo.reports`, plus `reparo.script_exhausted` and `reparo.problems`.

## Checks

**The payload.** Any `contract_version` but the integer 4 gets `UNSUPPORTED_CONTRACT_VERSION`. A
payload that breaks the schema, or a Recovery action definition Reparo can't use, gets
`INVALID_RECOVERY_PAYLOAD`, naming the definition and the rule. Both close with 1003. The rules for
`input_schema` are the backend's own file,
[`input_schema.json`](src/fake_reparo/input_schema.json).

The rest goes to `reparo.problems`, ends the Recovery with `INTERNAL_ERROR` and raises
`FakeReparoError` when the `async with` ends:

- **An Observation** must come within 60 s: a JSON frame `{"text", "image"}` with at least one of the
  two, then one binary JPEG or PNG if it announces an image, at `expected_size` if given.
- **The Pings.** FakeReparo sends a WebSocket Ping every `ping_interval` seconds (10), while the robot
  observes or performs an action too. A robot that sends nothing for `pong_timeout` seconds (60), Pongs included, is lost. There is
  no JSON `ping`.
- **An `abort`** needs an `error_code` of 255 characters at most and an `error_description` of 4096.
- **The script.** An `Act` the robot doesn't define, with inputs its definition doesn't allow, or with a
  Point outside the last image breaks the script, since Reparo never sends one. Use `SendRaw` for those.

To test a robot whose screen takes seconds to settle, delay its answer to `Observe()`: `seconds` in
`reparo.observations` says how long it took. To test one that loses Reparo, use `Freeze`.

## Adding what your Bridge knows

Subclass `FakeReparo` when the test can see the robot's screen: override `image_size()` for a
size that changes while the script plays, and `locate(target)`, which returns the x and y of your own
`DeferredPoint` targets.
The Playwright Bridge's
[`testing/_page.py`](../../src/reparo_playwright_bridge/testing/_page.py) does both.
