# Architecture

The application separates the user interface, serial lifecycle, and protocol decisions so command handling can be reasoned about independently of Qt.

For everyday use, see the [README](../README.md). Detailed user-interface,
protocol, and validation notes are in the [operational reference](operations.md);
packaging and tag-driven publishing are covered in [build and release](build-and-release.md).

## Components

- **CLI composition root** ([cli.py](../src/dexarm_pick_sort/cli.py)) parses device, config, and protocol options, then assembles the settings store, controller, and window.
- **Protocol engine** ([protocol.py](../src/dexarm_pick_sort/protocol.py)) is independent of Qt. It tracks the single in-flight unnumbered G-code line, acknowledgement timeout, input interpretation, and ordered dispatch.
- **Serial worker and controller** ([controller.py](../src/dexarm_pick_sort/controller.py)) run serial I/O in a `SerialWorker` `QObject` on a `QThread`; a GUI-facing controller facade communicates with it through Qt signals and slots. The worker polls nonblocking input on a 20 ms cadence. Opening the port waits two seconds and drains startup output before dispatch.
- **UI** ([ui.py](../src/dexarm_pick_sort/ui.py)) contains the main window and macro/editor dialogs. It presents the separate Command queue, serial trace, connection state, and controls for pause and cancellation. Compact macro buttons fill up to two rows using available width, with overflow in **More macros**. Native mnemonic escaping is confined to button/menu labels; stored names and submitted labels remain unchanged. Left-clicking a visible macro submits it; right-clicking opens the editor for that macro by stable ID, including while disconnected or faulted.
- **Storage** ([storage.py](../src/dexarm_pick_sort/storage.py)) defines `Macro` and `Settings`, reads the versioned JSON settings file, and writes it through a same-directory temporary file followed by atomic replacement.

## Command flow and state

Serial communication health is separate from protocol readiness. The worker reports `waiting` as soon as the port opens, `connected` after receiving bytes, and `waiting` again after more than two seconds of silence. Any incoming bytes refresh liveness, independently of trace filtering; writes do not. Closing or failing to open the port reports `disconnected`. The UI colors these states orange, green, and the system text color respectively. Silence alone does not reset or pause the command queue or block manual recovery; acknowledgment timeouts and actual protocol faults retain their existing handling.

Editor submissions enter through the controller submission boundary as ordered blocks in the Command queue. The controller returns a request ID; the editor clears only when the worker accepts that matching submission and the draft has not since changed. Rejection retains the draft. The queue labels manual blocks with their first nonempty stripped line. Newly appended blocks scroll into view while preserving the selected batch; status and acknowledgment updates preserve selection and scroll position.

The editor keeps up to 200 submitted multiline entries in session history. Up/Down browse history only at the text boundary, preserving normal arrow editing within multiline text; moving down past the newest entry restores the draft. The protocol engine dispatches at most one line at a time; responses update protocol state before the controller reports status to the UI and trace. A block can be cancelled while its commands remain unsent, but an already transmitted command cannot be recalled and an interrupted command is not automatically resent. Pause suspends dispatch without changing the state of a command already in flight.

An `ok` token at the start of a response acknowledges the in-flight command, including responses with additional `N`, `P`, or `B` fields. Busy or `wait` output does not. Position and firmware information responses are allowed. Acknowledgement is distinct from successful execution or completion of physical motion; user code may use `M400` for the firmware's motion-queue synchronization.

Response classification separates command diagnostics from loss of session synchronization. Ordinary `Error` / `Unknown command` responses flag the in-flight command, increment its batch's error count once per command, and leave the console available. They do not consume its acknowledgment: only the subsequent `ok` permits dispatch of the next line. Terminal error-bearing batches have status `completed_with_errors`; acknowledgment counts still include those commands. An idle diagnostic is reported without inventing a failed command. No automatic recovery command or retry is sent.

Definite firmware halts, resend/checksum/line-sequence failures, unexpected startup output, serial write failure, or acknowledgment timeout stop dispatch and require a new connection. These indicate a halted controller or an uncertain mapping between commands and acknowledgments. A firmware `Printer stopped ... use M999` diagnostic is recoverable; the user may issue recovery commands after acknowledgment. In this unnumbered protocol, `M999 S1` avoids the resend request generated by bare `M999` in the supplied Marlin firmware.

On disconnect, unsent work is discarded and an in-flight command is marked uncertain. The trace and editor contents remain visible. Trace entries are retained in memory and rendering is capped at 6,000 lines; they are persisted only when the user explicitly saves a trace. A session-local UI filter hides exact received idle `wait` lines without removing their raw entries or affecting protocol processing. Toggling it rebuilds the visible trace using the original timestamps. Clear log removes the raw entries and rendered trace, resetting the export boundary without changing controller state. Application logs use the platform application log directory. Settings default to `platformdirs.user_config_path("dexarm-pick-sort") / "settings.json"`, subject to the `--config` override.

## Extension boundary

Features that identify objects or derive locations should submit generated commands through the existing submission boundary. They should not open a second serial port or bypass the protocol engine; one ordered path preserves acknowledgement and cancellation semantics. Those features are future work and are not implemented here.

The protocol references are the [Bragauche DexArm serial implementation](https://github.com/Cilyan/bragauche/blob/master/bragauche/dexarmserial.py) and [Marlin's generic G-code queue](https://github.com/MarlinFirmware/Marlin/blob/2.1.x/Marlin/src/gcode/queue.cpp). The Marlin reference is not a guarantee about custom DexArm firmware. The maximum line-byte limit is configurable because firmware builds can differ.
