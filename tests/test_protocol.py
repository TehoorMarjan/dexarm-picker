"""Protocol tests never open a serial device or require GUI dependencies."""

import unittest
from dataclasses import FrozenInstanceError

from dexarm_pick_sort.protocol import ProtocolEngine, QueueBlock


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


class ProtocolTests(unittest.TestCase):
    def setUp(self):
        self.sent = []
        self.notices = []
        self.changes = []
        self.clock = FakeClock()
        self.engine = ProtocolEngine(
            self.sent.append, lambda: self.changes.append(True), self.notices.append,
            ack_timeout=10, clock=self.clock,
        )
        self.engine.connect()

    def test_long_batch_only_dispatches_one_line_per_exact_ack(self):
        commands = [f"G1 X{index}" for index in range(1000)]
        block_id = self.engine.submit("\n".join(commands), "Long move sequence")
        self.assertEqual(self.sent, [b"G1 X0\n"])
        self.assertEqual(self.engine.blocks[0].remaining, 1000)
        for index in range(1000):
            self.assertEqual(len(self.sent), index + 1)
            self.assertEqual(self.sent[index], (commands[index] + "\n").encode("ascii"))
            self.engine.receive("ok T:20.0 /0")
        block, = self.engine.blocks
        self.assertEqual(block.id, block_id)
        self.assertEqual((block.total, block.completed, block.remaining, block.status),
                         (1000, 1000, 0, "completed"))
        self.assertEqual(self.notices, [])

    def test_wait_busy_embedded_ok_and_okay_do_not_acknowledge(self):
        self.engine.submit("G0 X1\nG0 X2", "Move")
        for message in ("wait", "busy: processing", "echo:busy: processing", "echo:ok",
                        "temperature ok", "okay", "ok:1", "echo: unknown ok"):
            self.engine.receive(message)
            self.assertEqual(self.engine.blocks[0].completed, 0, message)
            self.assertEqual(len(self.sent), 1, message)
        self.engine.receive("  OK \r\n")
        self.assertEqual(self.sent, [b"G0 X1\n", b"G0 X2\n"])

    def test_snapshots_are_immutable_and_do_not_change_in_place(self):
        self.engine.submit("G0 X1\nG0 X2", "Move")
        original = self.engine.blocks
        self.assertIsInstance(original, tuple)
        with self.assertRaises(FrozenInstanceError):
            original[0].completed = 20
        self.engine.receive("ok")
        self.assertEqual(original[0].completed, 0)
        self.assertEqual(self.engine.blocks[0].completed, 1)

    def test_cancel_pending_batch_and_active_tail(self):
        first = self.engine.submit("G0 X1\nG0 X2\nG0 X3", "First")
        second = self.engine.submit("M1000\nM1001", "Second")
        third = self.engine.submit("G0 Z20", "Third")
        self.engine.cancel(second)
        self.engine.cancel(first)
        first_view, second_view, third_view = self.engine.blocks
        self.assertEqual((first_view.remaining, first_view.status), (1, "running"))
        self.assertEqual((second_view.remaining, second_view.status), (0, "cancelled"))
        self.assertEqual(third_view.id, third)
        self.engine.receive("ok")
        self.assertEqual(self.sent, [b"G0 X1\n", b"G0 Z20\n"])
        self.assertEqual(self.engine.blocks[0].status, "cancelled")
        self.assertEqual(self.engine.blocks[0].completed, 1)
        self.assertEqual(self.notices, ["Cancelled 2 unsent command(s) in Second.",
                                       "Cancelled 2 unsent command(s) in First."])

    def test_pause_keeps_inflight_ack_but_delays_new_dispatch(self):
        self.engine.submit("G0 X1\nG0 X2", "Move")
        self.engine.pause()
        self.engine.receive("ok")
        self.assertEqual(self.sent, [b"G0 X1\n"])
        self.assertEqual(self.engine.blocks[0].status, "paused")
        self.engine.resume()
        self.assertEqual(self.sent, [b"G0 X1\n", b"G0 X2\n"])

    def test_disconnect_clears_all_pending_and_marks_inflight_uncertain(self):
        self.engine.submit("G0 X1\nG0 X2", "Active")
        self.engine.submit("M1000", "Waiting")
        self.engine.disconnect("Cable removed")
        self.assertFalse(self.engine.connected)
        active, waiting = self.engine.blocks
        self.assertEqual((active.status, active.completed, active.remaining), ("uncertain", 0, 0))
        self.assertEqual((waiting.status, waiting.remaining), ("cancelled", 0))
        self.engine.receive("ok")
        self.engine.connect()
        self.assertEqual(len(self.sent), 1)
        self.assertTrue(any("may have executed" in item for item in self.notices))
        self.engine.submit("G0 Z20", "New session")
        self.assertEqual(self.sent[-1], b"G0 Z20\n")

    def test_firmware_faults_latch_and_do_not_consume_stale_ack(self):
        for message in ("Resend: 1", "rs N1", "Error: checksum mismatch",
                        "start", "echo:Marlin 1.1.0", "echo:PowerUp", "!! Printer halted",
                        "Error:Printer halted. kill() called!", "echo:Error:kill() called!",
                        "Error: KILLED", "echo:Error:Resend: 1", "Error:!! emergency stop",
                        "eRrOr: ChEcKsUm MiSmAtCh, Last Line: 0",
                        "echo:Error:No Checksum with line number, Last Line: 0",
                        "Error:No Line Number with checksum, Last Line: 0",
                        "Error:Line Number is not Last Line Number+1, Last Line: 0",
                        "Error:Line number mismatch", "Error:Line sequence out of order",
                        "Checksum mismatch, Last Line: 0", "echo:No Checksum with line number"):
            with self.subTest(message=message):
                self.engine.disconnect()
                self.engine.connect()
                self.engine.submit("G0 X1\nG0 X2", "Move")
                count = len(self.sent)
                self.engine.receive(message)
                self.assertIsNotNone(self.engine.fault)
                self.engine.receive("ok")
                self.engine.resume()
                self.engine.connect()  # Cannot bypass the required disconnect.
                self.assertIsNotNone(self.engine.fault)
                self.assertEqual(len(self.sent), count)
                self.assertEqual(self.engine.blocks[-1].completed, 0)
                with self.assertRaises(ValueError):
                    self.engine.submit("G0 Z20", "Forbidden")
        self.engine.disconnect()
        self.engine.connect()
        self.assertIsNone(self.engine.fault)

    def test_command_error_waits_for_ack_then_continues_without_reconnect(self):
        self.engine.submit("M888 P6\nM114", "Rotary and position")
        self.engine.receive("ERROR:send font model cmd fail!!!")
        block, = self.engine.blocks
        self.assertEqual((block.completed, block.errors, block.remaining), (0, 1, 2))
        self.assertIsNone(self.engine.fault)
        self.assertEqual(self.sent, [b"M888 P6\n"])
        self.engine.receive("echo:Unknown command: M888")
        self.engine.receive("ERROR:additional diagnostic for the same command")
        self.assertEqual(self.engine.blocks[0].errors, 1)
        errors_reported = self.notices.copy()
        self.engine.receive("ok")
        self.assertEqual(self.sent, [b"M888 P6\n", b"M114\n"])
        self.assertEqual(self.engine.blocks[0].errors, 1)
        self.engine.receive("ok")
        block, = self.engine.blocks
        self.assertEqual((block.completed, block.errors, block.status),
                         (2, 1, "completed_with_errors"))
        self.assertEqual(self.notices, errors_reported)
        self.assertEqual(self.notices, [
            "Firmware command error: ERROR:send font model cmd fail!!!",
            "Firmware command error: echo:Unknown command: M888",
            "Firmware command error: ERROR:additional diagnostic for the same command",
        ])

    def test_each_acknowledged_error_command_is_counted_once(self):
        self.engine.submit("G999\nG998", "Unknown commands")
        for _ in range(2):
            self.engine.receive('echo:Unknown command: "G999"')
            self.engine.receive("Error:command rejected")
            self.engine.receive("ok")
        block, = self.engine.blocks
        self.assertEqual((block.completed, block.errors, block.status),
                         (2, 2, "completed_with_errors"))
        self.assertEqual(self.notices, [
            'Firmware command error: echo:Unknown command: "G999"',
            "Firmware command error: Error:command rejected",
        ] * 2)

    def test_cancelled_batch_retains_reported_error_count(self):
        block_id = self.engine.submit("M888 P6\nM114", "Rotary")
        self.engine.receive("ERROR:send font model cmd fail!!!")
        self.engine.cancel(block_id)
        self.engine.receive("ok")
        block, = self.engine.blocks
        self.assertEqual((block.completed, block.errors, block.remaining, block.status),
                         (1, 1, 0, "cancelled"))

    def test_idle_command_errors_are_noticed_without_creating_a_batch(self):
        self.engine.receive("Error:send font model cmd fail!!!")
        self.engine.receive('echo:Unknown command: "G999"')
        self.assertEqual(self.engine.blocks, ())
        self.assertIsNone(self.engine.fault)
        self.assertEqual(len(self.notices), 2)
        idle_notices = [
            "Firmware command error: Error:send font model cmd fail!!!",
            'Firmware command error: echo:Unknown command: "G999"',
        ]
        self.assertEqual(self.notices, idle_notices)
        self.engine.submit("M114", "Position")
        self.engine.receive("ok")
        self.assertEqual(self.engine.blocks[0].status, "completed")
        self.assertEqual(self.engine.blocks[0].errors, 0)
        self.assertEqual(self.notices, idle_notices)

    def test_printer_stopped_error_allows_manual_m999_after_ack(self):
        self.engine.submit("G0 X1", "Move")
        self.engine.receive("Error:Printer stopped due to errors. Fix the error and use M999 to restart.")
        self.assertIsNone(self.engine.fault)
        self.assertEqual(self.sent, [b"G0 X1\n"])
        self.engine.receive("ok")
        self.engine.submit("M999 S1", "Manual recovery")
        self.assertEqual(self.sent, [b"G0 X1\n", b"M999 S1\n"])
        self.engine.receive("ok")
        self.assertEqual(self.engine.blocks[-1].status, "completed")

    def test_generic_descriptions_of_fault_words_do_not_latch(self):
        self.engine.submit("M888 P6", "Diagnostic")
        for message in ("Error:cannot report Printer halted status", "Error:invalid KILLED parameter",
                        "Error:command description says kill() called", "Error:checksum setting differs",
                        "Error:send font model cmd fail!!!"):
            self.engine.receive(message)
            self.assertIsNone(self.engine.fault, message)
        self.engine.receive("ok")
        self.assertEqual(self.engine.blocks[0].errors, 1)

    def test_queue_block_error_default_preserves_existing_constructor(self):
        block = QueueBlock("id", "label", 1, 1, 0, "completed")
        self.assertEqual(block.errors, 0)

    def test_rotary_trace_replay_and_subsequent_manual_queries(self):
        # Exact RX messages/timing from dexarm-trace-20261219-060337.txt,
        # relative to its M1112 TX at 06:03:00.702. Nothing touches hardware.
        self.engine.submit("M1112\nM888 P6", "Home and select rotary")
        incoming = (
            (0.012, "M1112\r\n"),
            (0.013, "Position Sensor Diff A:2 B: -330 C: -387"),
            (1.892, "Position Sensor Diff A:0 B: 3 C: 6"),
            (2.012, "echo:busy: processing"),
            (2.092, "Position Sensor Diff A:0 B: 0 C: 1"),
            (2.153, "Position Sensor Diff A:0 B: 0 C: -1"),
            (2.232, "Position Sensor Diff A:0 B: 1 C: 0"),
            (2.292, "Position Sensor Diff A:0 B: 0 C: 0"),
            (2.292, "ok"),
            (2.295, "wait"),
            (2.313, "THE CURRENT MODULE IS ROTARY\r\n"),
            (2.332, "echo:Settings Stored (693 bytes; crc 15278)"),
            (2.633, "receive time out......\r\n"),
            (2.633, "\r\n"),
            (3.652, "receive time out......\r\n"),
            (3.653, "\r\n"),
            (3.653, "receive time out......\r\n"),
            (3.653, "\r\n"),
            (4.652, "receive time out......\r\n"),
            (4.653, "\r\n"),
            (4.653, "ERROR:send font model cmd fail!!!\r\n"),
            (4.655, "\r\n"),
            (4.752, "ok"),
            (4.753, "wait"),
        )
        expected = 1
        for timestamp, message in incoming:
            self.clock.now = timestamp
            self.engine.receive(message)
            self.assertIsNone(self.engine.fault, message)
            if message == "ok":
                expected = 2
            self.assertEqual(len(self.sent), expected)
        for second in range(5, 36):
            self.clock.now = second + 0.752
            self.engine.receive("wait")
            self.engine.tick()
        block, = self.engine.blocks
        self.assertEqual((block.completed, block.errors, block.status),
                         (2, 1, "completed_with_errors"))
        self.engine.submit("M114\nM105", "Later queries")
        self.engine.receive("X:0 Y:300 Z:0")
        self.engine.receive("ok")
        self.engine.receive("ok T:20.0 /0")
        self.assertEqual(self.sent, [b"M1112\n", b"M888 P6\n", b"M114\n", b"M105\n"])
        self.assertEqual(self.engine.blocks[-1].status, "completed")

    def test_busy_extends_timeout_but_wait_does_not(self):
        self.engine.submit("G0 X1\nG0 X2", "Move")
        self.clock.advance(9)
        self.engine.receive("echo:busy: processing")
        self.clock.advance(2)
        self.engine.tick()
        self.assertIsNone(self.engine.fault)
        self.engine.receive("wait")
        self.clock.advance(8)
        self.engine.tick()
        self.assertIsNotNone(self.engine.fault)
        self.assertEqual(self.engine.blocks[0].status, "uncertain")
        self.engine.receive("ok")
        self.clock.advance(100)
        self.engine.tick()
        self.assertEqual(self.sent, [b"G0 X1\n"])

    def test_send_failure_is_uncertain_and_never_retried(self):
        attempted = []

        def broken_send(payload):
            attempted.append(payload)
            raise OSError("partial serial write")

        engine = ProtocolEngine(broken_send, lambda: None, self.notices.append, clock=self.clock)
        engine.connect()
        engine.submit("M1000\nG0 Z10", "Pick")
        self.assertIn("partial serial write", engine.fault)
        self.assertEqual(engine.blocks[0].status, "uncertain")
        engine.receive("ok")
        engine.resume()
        engine.tick()
        self.assertEqual(attempted, [b"M1000\n"])

    def test_late_ack_cannot_restart_dispatch_before_next_timer_tick(self):
        self.engine.submit("M1000\nG0 Z20", "Pick")
        self.clock.advance(11)
        self.engine.receive("ok")
        self.assertIsNotNone(self.engine.fault)
        self.assertEqual(self.engine.blocks[0].completed, 0)
        self.assertEqual(self.sent, [b"M1000\n"])

    def test_validation_is_atomic_and_strips_semicolon_comments(self):
        self.engine.pause()
        for text in ("", "; comment only", "G0 X1\nG0 Xé", "G0\x00X1", "G0\tX1",
                     "G0 X1\x7f", "N1 G0 X1", "n12G0 X1", "G0 X1*12", "G" * 96):
            with self.subTest(text=text):
                with self.assertRaises(ValueError):
                    self.engine.submit(text, "Invalid")
                self.assertEqual(self.engine.blocks, ())
                self.assertEqual(self.sent, [])
        self.engine.submit("\r\n ; intro\r\nG0 X1 ; comment\n\n M1000 ", "Move")
        self.engine.resume()
        self.engine.receive("ok")
        self.assertEqual(self.sent, [b"G0 X1\n", b"M1000\n"])

    def test_line_limit_excludes_newline_and_is_configurable(self):
        engine = ProtocolEngine(self.sent.append, lambda: None, self.notices.append, max_line_bytes=5)
        engine.connect()
        engine.submit("G0 X1", "Fits")
        self.assertEqual(self.sent, [b"G0 X1\n"])
        with self.assertRaises(ValueError):
            engine.submit("G0 X10", "Too long")
        self.assertEqual(len(engine.blocks), 1)

    def test_disconnected_submit_rejected_and_history_bounded(self):
        self.engine.disconnect()
        with self.assertRaises(ValueError):
            self.engine.submit("G0 X1", "Move")
        self.engine.connect()
        for index in range(205):
            self.engine.submit("M114", str(index))
            self.engine.receive("ok")
        self.assertEqual(len(self.engine.blocks), 200)
        self.assertEqual(self.engine.blocks[0].label, "5")
        self.engine.disconnect()
        self.engine.connect()
        self.assertEqual(len(self.engine.blocks), 200)


if __name__ == "__main__":
    unittest.main()
