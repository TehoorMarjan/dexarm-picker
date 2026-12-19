"""Application entry point and composition root."""

from pathlib import Path
import sys

import click
from loguru import logger
from platformdirs import user_log_path


@click.command()
@click.option("-d", "--device", help="Open this serial port immediately (e.g. /dev/ttyACM0 or COM3).")
@click.option("-b", "--baudrate", type=click.IntRange(min=1), default=None, help="Serial baud rate (default: saved value or 115200).")
@click.option("--config", type=click.Path(path_type=Path, dir_okay=False), help="Use a different JSON configuration file.")
@click.option("--ack-timeout", type=click.FloatRange(min=1), default=30.0, show_default=True, help="Seconds without acknowledgment or busy response before halting the queue.")
@click.option("--max-line-bytes", type=click.IntRange(min=16, max=4096), default=95, show_default=True, help="Firmware command-line limit, excluding the newline.")
@click.option("--debug", is_flag=True, help="Enable detailed application diagnostics.")
def main(device, baudrate, config, ack_timeout, max_line_bytes, debug):
    """Explore and control a DexArm using G-code over serial."""
    logger.remove()
    logger.add(sys.stderr, level="DEBUG" if debug else "INFO")
    try:
        log_dir = user_log_path("dexarm-pick-sort", ensure_exists=True)
        logger.add(log_dir / "application.log", rotation="5 MB", retention=3,
                   level="DEBUG" if debug else "INFO", backtrace=False, diagnose=False)
    except OSError as exc:
        logger.warning("File logging unavailable: {}", exc)

    from PySide6.QtWidgets import QApplication
    from .controller import Controller
    from .storage import SettingsStore
    from .ui import MainWindow

    store = SettingsStore(config)
    try:
        settings = store.load()
    except (OSError, ValueError) as exc:
        raise click.ClickException(f"Cannot load configuration: {exc}. Fix it or select another file with --config.") from exc
    if device:
        settings.device = device
    if baudrate is not None:
        settings.baudrate = baudrate

    app = QApplication([sys.argv[0]])
    app.setApplicationName("DexArm Picker")
    app.setOrganizationName("dexarm-pick-sort")
    controller = Controller(ack_timeout=ack_timeout, max_line_bytes=max_line_bytes)
    app.aboutToQuit.connect(controller.shutdown)
    window = MainWindow(settings, store, controller)
    window.show()
    controller.refresh_ports()
    if device:
        controller.connect_device(device, settings.baudrate)
    logger.info("DexArm Picker started")
    try:
        result = app.exec()
    finally:
        controller.shutdown()
    logger.info("DexArm Picker exited")
    sys.exit(result)
