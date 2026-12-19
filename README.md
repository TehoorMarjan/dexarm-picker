# DexArm Pick & Sort

A desktop serial console for sending user-authored G-code to a DexArm. It provides a small macro library, an editor, and a visible command trace. It does not configure or move the arm automatically.

## Requirements and setup

Use Python 3.14 or 3.15. Install [PDM](https://pdm-project.org/) and the project, including its test group:

```sh
pdm install -G test
```

Start the application disconnected, then choose a device in the device selector:

```sh
pdm run pick
```

To select a device and baud rate explicitly:

```sh
pdm run pick -d /dev/ttyACM0 -b 115200
```

The command accepts `-d/--device`, `-b/--baudrate` (defaulting to the saved value or `115200`), `--config PATH`, `--ack-timeout` (default 30 seconds), `--max-line-bytes` (default 95), and `--debug`. Use `pdm run pick --help` for the installed command's option details. The maximum line length depends on the firmware build; set it to the limit for your device.

Run the test suite with:

```sh
QT_QPA_PLATFORM=offscreen pdm run pytest
```

## Using the application

Compact macro buttons fill two rows according to the available window width; remaining macros are available from **More macros**. Resizing reveals or moves buttons into the dropdown while preserving their configured order. Names display literal characters, including `&`. Left-click a visible macro button to submit it; right-click to open its editor preselected for that macro. Editing is available while disconnected or faulted. Saving persists the changes; cancelling the dialog discards them. Macros are user-authored; the application ships with no preset motion macros.

The connection indicator is green after receiving data from the robot, orange while waiting for the first reply or after more than two seconds without incoming data, and the system text color when disconnected. Incoming idle `wait` messages count even when hidden from the trace. Orange indicates communication uncertainty without blocking manual recovery commands once the serial startup period has finished.

Press Enter in the editor to submit and Shift+Enter to insert a newline. The Command queue labels a manual submission using its first nonempty line. The editor clears only after the worker accepts the submission; validation failure keeps the draft, and edits made while submission is pending are preserved. Use Up/Down at the editor boundary to browse the session's last 200 submitted multiline entries; Down at the newest entry restores the current draft. Normal arrow movement within the text continues to edit multiline code. Submissions appear as cancellable blocks in the separate Command queue; the trace shows serial activity.

Newly appended queue blocks scroll into view, including when older rows have been discarded. Your selected batch remains selected for cancellation; status and acknowledgement updates preserve the scroll position.

Routine acknowledgment notifications and static instructional hints are omitted. Queue status and real errors remain visible, along with empty-state placeholders.

Submissions are appended in order and are not interleaved. Cancel removes commands that have not yet been sent; it cannot undo motion already accepted by the controller, and an interrupted command is not automatically resent. Pause stops further dispatch while connected. On disconnect, pending commands are discarded; the trace and editor contents are retained, and any in-flight command is shown as uncertain.

The trace is held in memory, with at most 6,000 rendered lines. Toggle **Show wait messages** to show or hide received idle `wait` lines, including earlier messages. Hidden waits are retained and included in **Save trace** exports. **Clear log** discards the current trace from both the view and memory; subsequent exports contain only traffic received or sent after clearing. Clearing does not affect the connection, command queue, editor, application logs, or previously saved files. The visibility choice lasts for the current application session.

UART traffic is not automatically saved. Application logs use the platform's application log directory (on Linux, typically `~/.local/state/dexarm-pick-sort/log/application.log`). Settings use `platformdirs`' user configuration directory (on Linux, `~/.config/dexarm-pick-sort/settings.json`); `--config PATH` selects another settings file.

## Serial and motion safety

The application sends unnumbered G-code one line at a time. An `ok` token at the start of a response acknowledges the command, including responses with additional `N`, `P`, or `B` fields; `wait` and busy messages do not acknowledge a command. An acknowledgement means the line was accepted, not that physical motion has completed. `M400` can be used in user-authored code when firmware-level motion completion is required.

Ordinary firmware `Error` and `Unknown command` responses are reported without locking the console. The application still waits for the command's `ok` before sending another line, then continues the queue. Affected batches remain marked **completed with errors**; the **Acknowledged** count does not imply that every action succeeded. You can send diagnostic or recovery commands without reconnecting. An error never triggers an automatic retry.

Definite firmware halts (such as `Printer halted` / `kill()`), resend requests, checksum/line-number synchronization errors, unexpected controller restarts, serial write failures, and acknowledgment timeouts still stop dispatch. Reconnect after resolving the underlying problem; a killed controller may need a hardware reset. A timeout cannot establish whether the last command executed, so automatically sending further commands would risk associating a delayed reply with the wrong command. Position and firmware information responses are allowed. Blank lines and lines beginning with `;` are ignored, and oversized lines are rejected. Opening the serial connection includes a startup wait and input drain for startup output; it does not send initialization or motion commands.

For example, DexArm's `ERROR:send font model cmd fail!!!` reports an internal rotary-module communication problem. If followed by `ok`, it does not invalidate the USB command stream. `M888 P6` selects that rotary module; the standard pump module is `P2`. Module selection changes and saves the tool offset and can cause motion, so choose the mode appropriate to the attached hardware.

The protocol implementation draws on the [Bragauche DexArm serial reference](https://github.com/Cilyan/bragauche/blob/master/bragauche/dexarmserial.py) and the [Marlin command queue](https://github.com/MarlinFirmware/Marlin/blob/2.1.x/Marlin/src/gcode/queue.cpp). The Marlin source describes generic Marlin behavior; it does not guarantee that custom DexArm firmware behaves identically.

## Validation

Automated validation covers protocol flow control, recoverable command errors followed by acknowledgment, fatal and synchronization faults, persistence, keyboard and macro interactions, trace export, and real pseudo-terminal connection/disconnection handling. The reported rotary-module error exchange is covered by a regression test. The UI was also inspected using an offscreen render. Linux with Python 3.14 is the tested runtime; Python 3.15 is allowed by the dependency range but has not been tested here.

A physical DexArm at `/dev/ttyACM0` was queried with `M115` and `M114` only. It reported Marlin `2.0.5.4`, and both commands were acknowledged. No motion command was sent.

See [docs/architecture.md](docs/architecture.md) for the application structure and command-flow boundaries.
