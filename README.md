# DexArm Pick & Sort

A desktop control desk for your DexArm: send G-code, save repeatable command
sequences as macros, and see what the robot sends back.

![DexArm control desk showing connection controls, macros, the command editor, command queue, and serial trace](assets/screenshot-gui.png)

*The screenshot shows a personal macro collection. Your first launch starts with
an empty macro library, ready for your own commands.*

## Get started on Windows

1. Download **pick.exe** from [GitHub Releases](https://github.com/TehoorMarjan/dexarm-picker/releases).
2. Save it in a folder of your choice and double-click it.
3. Connect your DexArm as described below.

The download is for **Windows x64**. You do not need to install Python or PDM.
The app starts disconnected and does not home, configure, or move the arm on
its own. You decide which commands to send.

## Connect your DexArm

Power on the arm and connect it to your computer with a USB data cable. Close
other serial monitors or robot-control apps that might already be using it.

### Windows

1. Open **Device Manager → Ports (COM & LPT)** and find the arm's serial port,
   for example **COM3**. Unplugging and reconnecting the USB cable can help you
   identify which entry belongs to the arm.
2. In the app, click **Refresh** and select that port under **Serial port**.
   You can also type the port name yourself.
3. Set **Baud** to **115200**, unless your firmware uses a different rate.
4. Click **Connect** and allow a few seconds for the serial connection to settle.

If no port appears, check the power and data cable. If Device Manager shows an
unrecognized USB device, install the appropriate USB serial driver supplied by
the device manufacturer, then refresh the list.

### Linux

The connection controls work the same way, but the port name is usually
`/dev/ttyACM0` or `/dev/ttyUSB0`. Plug in the arm, click **Refresh**, select its
port, set **Baud**, and click **Connect**.

The Windows executable does not run natively on Linux. Use a Linux build, or
follow the [contributor setup](#contributing) to run the app with PDM.

If connecting fails with **Permission denied**, check the port's owner and group:

```sh
ls -l /dev/ttyACM0
id -nG
```

Replace the device path with yours. Your user needs access to its serial-device
group. On Debian/Ubuntu this is commonly `dialout`:

```sh
sudo usermod -aG dialout "$USER"
```

Other distributions may use a different group, such as `uucp`. Use the group
shown for your device, then log out and back in before trying again.

### Check the connection

The top-right indicator shows **Connected** in green after data arrives from
the robot. **Waiting for reply** in orange means no data has arrived recently;
it does not necessarily mean the port is closed.

For a first check, send `M115` as described below. It requests firmware
information without commanding motion. Click **Disconnect** when you are done.

## Send commands or a short program

1. Connect the arm.
2. Type or paste G-code into the **Command editor**, with one command per line.
3. Click **Enqueue commands**, or press **Enter**, to submit the whole editor.
4. Watch **Command queue** for progress and **Serial trace** for replies.

For example, this two-line program requests firmware information and the
reported position without commanding movement:

```gcode
M115
M114
```

Use **Shift+Enter** to add a line without sending. You can paste a longer program
into the editor in the same way. Blank lines and lines starting with `;` are
ignored. The app sends commands in order; a later submission waits behind
earlier work rather than mixing its lines into it.

The editor clears when the submission is accepted. If validation fails, your
draft stays in place. Use **Up/Down** at the start/end of the editor to recall
previous submissions from the current session.

### Pause, cancel, and inspect

- **Pause** stops sending further commands; **Resume** continues dispatch.
- Select a batch in **Command queue**, then click **Cancel selected** to discard
  its commands that have not yet been sent.
- **Save trace…** exports the serial conversation for later inspection or
  troubleshooting. Traffic is not automatically saved.
- Uncheck **Show wait messages** to hide repetitive idle messages.
- **Clear log** clears the trace, not your editor, macros, or command queue.

**Pause, cancel, and disconnect are not emergency stops:** they cannot undo
motion already accepted by the arm. Likewise, an acknowledgement means the arm
accepted a command, not that physical movement has finished. Check your code,
tool setup, and workspace before sending motion commands. After a disconnect,
pending work is discarded rather than automatically replayed.

## Create and organize macros

A macro is a named sequence of G-code commands you want to use again. You can
create and edit macros while disconnected; saving a macro does not execute it.

### Program a macro

1. Click **Manage macros…**, then **Add**.
2. Enter a short **Name**, such as `Check robot`.
3. In **Commands**, enter one G-code command per line. For a first macro, use
   the `M115` / `M114` example above.
4. Click **Save** to keep your changes and return to the main window.

Each macro needs both a name and commands. Macros and their order are saved
between launches; **Cancel** discards your changes to the macro library.

### Organize and edit

- Select a macro in **Manage macros…** to change its name or commands.
- Use **↑ / ↓** to move it in the list. Put frequently used macros first.
- Use **Remove** to delete the selected macro, then **Save**.
- Right-click a visible macro button to open its editor directly.

The main window shows up to two rows of macro buttons. If they do not all fit,
the rest appear under **More macros**. Widening the window reveals more buttons
while keeping your chosen order.

### Run a macro

Connect the arm, then **left-click the macro's button** or choose it from
**More macros**. This immediately enqueues its commands as one named batch;
it does not just load them into the editor. Follow its progress in
**Command queue**, just like a manual submission.

## Contributing

### Set up a PDM workspace

Install Git, [Python](https://www.python.org/downloads/), and
[PDM](https://pdm-project.org/). **Python 3.14 is the tested development and build
version**; the project also allows Python 3.15, which has not been validated here.

Clone the repository and install its locked dependencies, including the test
tools. PDM creates and manages the project's virtual environment:

```sh
git clone https://github.com/TehoorMarjan/dexarm-picker.git
cd dexarm-picker
pdm use 3.14
pdm install --frozen-lockfile -G test
pdm run pick
```

You do not need to activate the virtual environment manually. The source app
has the same interface as the executable. To choose a port from the terminal:

```sh
# Windows
pdm run pick -d COM3 -b 115200

# Linux
pdm run pick -d /dev/ttyACM0 -b 115200
```

Use `pdm run pick --help` for all command-line options.

### Run tests

```sh
pdm run pytest
```

For headless Linux environments:

```sh
QT_QPA_PLATFORM=offscreen pdm run pytest
```

### Build an executable

```sh
pdm install --frozen-lockfile -G build
pdm run build-exe
```

Build on Windows for `dist/pick.exe`, or on Linux for `dist/pick`. PyInstaller
does not cross-compile Windows executables from Linux.

## Further reading

- [Architecture](docs/architecture.md): components, command flow, and extension boundaries.
- [Operational reference](docs/operations.md): advanced options, settings and logs,
  protocol details, troubleshooting notes, and validation history.
- [Build and release guide](docs/build-and-release.md): packaging details and
  publishing a Windows release with a `vX.Y.Z` tag.
