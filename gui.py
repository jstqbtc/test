
#!/usr/bin/env python3
"""
Simple Thermocouple Monitor (3 channels, "current values only")
- Minimal GUI with Tkinter (if available): shows only the latest 3 values in large text.
- Headless CLI fallback if Tkinter is unavailable (prints to stdout; optional CSV logging).
- Sensor backends:
    * SerialPicoThermocouples: read 3 temps from a Raspberry Pi Pico data logger via USB serial.
      Expect one line per reading, e.g. "25.1,26.0,27.3" (CSV) or "T1:25.1 T2:26.0 T3:27.3".
    * SimulatedThermocouples: random-walk values (used if serial not configured/available).
- Tiny test suite:  `python3 thermocouple_gui.py --run-tests`

Notes for Pico Data Logger:
  - Set the serial port with `--serial-port /dev/ttyACM0` (Linux), `/dev/tty.usbmodemXXXX` (macOS), or `COM3` (Windows).
  - Default baud is 115200 (change with `--baud 115200`).
  - If Tkinter is missing, the program will run headless.

Examples:
  GUI (auto if available):      python3 thermocouple_gui.py
  Force headless:               python3 thermocouple_gui.py --no-gui --interval-ms 500
  Headless + CSV:               python3 thermocouple_gui.py --no-gui --serial-port COM3 --log out.csv
  Use Pico serial (GUI):        python3 thermocouple_gui.py --serial-port /dev/ttyACM0
  Run tests:                    python3 thermocouple_gui.py --run-tests
"""

from __future__ import annotations
import os
import sys
import csv
import math
import time
import random
import signal
import argparse
from dataclasses import dataclass
from datetime import datetime
from typing import Iterable, Tuple, Optional, List

# ----------------------------- GUI availability ----------------------------- #
GUI_AVAILABLE = False
_tk_error: Optional[str] = None

if os.environ.get("FORCE_HEADLESS", "").strip():
    GUI_AVAILABLE = False
else:
    try:
        import tkinter as tk  # type: ignore
        from tkinter import ttk, messagebox  # type: ignore
        GUI_AVAILABLE = True
    except Exception as e:
        _tk_error = f"Tkinter not available: {e}"
        GUI_AVAILABLE = False

# ---------------------------- Sensor Abstractions ---------------------------- #
class Sensor:
    """Abstract 3-channel sensor."""
    def read_all(self) -> Tuple[float, float, float]:
        raise NotImplementedError

class SimulatedThermocouples(Sensor):
    def __init__(self, base: Tuple[float, float, float] = (25.0, 26.0, 27.0)):
        self.values = list(base)
    def _step(self, v: float) -> float:
        return v + random.uniform(-0.25, 0.25)
    def read_all(self) -> Tuple[float, float, float]:
        self.values = [self._step(v) for v in self.values]
        return float(self.values[0]), float(self.values[1]), float(self.values[2])

class SerialPicoThermocouples(Sensor):
    """Read 3 temperatures from a Pico data logger over serial.
    - Expects a line like: "25.10,26.02,27.31"  (CSV)
      or formats containing 3 floats like: "T1:25.10 T2:26.02 T3:27.31"
    """
    def __init__(self, port: str, baud: int = 115200, timeout: float = 1.0):
        try:
            import serial  # type: ignore
        except Exception as e:
            raise RuntimeError("pyserial is required: pip install pyserial") from e
        try:
            self._ser = serial.Serial(port=port, baudrate=baud, timeout=timeout)
        except Exception as e:
            raise RuntimeError(f"Failed to open serial port {port}: {e}")

    @staticmethod
    def _extract_floats(s: str) -> Optional[Tuple[float, float, float]]:
        # Try CSV first
        parts = [p.strip() for p in s.replace("\r", "").split("\n") if p.strip()]
        if not parts:
            return None
        line = parts[-1]
        # CSV path
        if "," in line:
            try:
                vals = [float(x) for x in line.split(",")]
                if len(vals) >= 3:
                    return vals[0], vals[1], vals[2]
            except Exception:
                pass
        # Generic float extraction
        import re
        nums = [float(m.group(0)) for m in re.finditer(r"[-+]?\d+(?:\.\d+)?", line)]
        if len(nums) >= 3:
            return nums[0], nums[1], nums[2]
        return None

    def read_all(self) -> Tuple[float, float, float]:
        raw = self._ser.readline().decode(errors='ignore')
        vals = self._extract_floats(raw)
        if not vals:
            raise RuntimeError("No/invalid data from Pico")
        return float(vals[0]), float(vals[1]), float(vals[2])

# ----------------------------- Runtime selection ----------------------------- #

def make_sensor(args: argparse.Namespace) -> Sensor:
    # Priority: CLI serial -> ENV serial -> Simulation
    port = args.serial_port or os.environ.get("PICO_SERIAL_PORT")
    if port:
        try:
            return SerialPicoThermocouples(port=port, baud=args.baud)
        except Exception as e:
            print(f"[warn] Serial unavailable, falling back to simulated: {e}")
    return SimulatedThermocouples()

# ------------------------------- Minimal GUI -------------------------------- #
if GUI_AVAILABLE:
    class MinimalGUI:
        """Simple window that shows current 3 values only."""
        def __init__(self, root, args: argparse.Namespace):
            self.root = root
            self.root.title("Thermocouple Monitor (3ch - current only)")
            self.root.geometry("520x260")
            self.interval_ms = max(100, int(args.interval_ms))
            self.sensor = make_sensor(args)
            self.running = False

            outer = ttk.Frame(root, padding=12)
            outer.pack(fill=tk.BOTH, expand=True)

            # Interval control
            top = ttk.Frame(outer)
            top.pack(fill=tk.X)
            ttk.Label(top, text="Interval (ms):").pack(side=tk.LEFT)
            self.interval_var = tk.IntVar(value=self.interval_ms)
            ttk.Entry(top, textvariable=self.interval_var, width=8).pack(side=tk.LEFT, padx=(6, 12))

            self.status_var = tk.StringVar(value=self._status_text())
            ttk.Label(top, textvariable=self.status_var).pack(side=tk.LEFT)

            # Readouts
            grid = ttk.Frame(outer)
            grid.pack(fill=tk.BOTH, expand=True, pady=(16, 8))
            self.readout_vars = [tk.StringVar(value="--.- °C") for _ in range(3)]
            for i in range(3):
                frm = ttk.Labelframe(grid, text=f"Channel {i+1}", padding=10)
                frm.grid(row=0, column=i, padx=6, sticky="nsew")
                ttk.Label(frm, textvariable=self.readout_vars[i], font=("Helvetica", 32, "bold")).pack()
            for i in range(3):
                grid.columnconfigure(i, weight=1)

            # Buttons
            btns = ttk.Frame(outer)
            btns.pack(fill=tk.X)
            self.start_btn = ttk.Button(btns, text="Start", command=self.start)
            self.stop_btn = ttk.Button(btns, text="Stop", command=self.stop, state=tk.DISABLED)
            self.start_btn.pack(side=tk.LEFT)
            self.stop_btn.pack(side=tk.LEFT, padx=6)

            # Footer
            self.footer_var = tk.StringVar(value="Ready")
            ttk.Label(outer, textvariable=self.footer_var).pack(anchor="w")

        def _status_text(self) -> str:
            return "SIMULATED" if isinstance(self.sensor, SimulatedThermocouples) else "PICO-SERIAL"

        def start(self):
            try:
                self.interval_ms = max(100, int(self.interval_var.get()))
            except Exception:
                messagebox.showerror("Invalid interval", "Enter an integer (ms)")
                return
            self.running = True
            self.start_btn.config(state=tk.DISABLED)
            self.stop_btn.config(state=tk.NORMAL)
            self.footer_var.set(f"Polling every {self.interval_ms} ms")
            self._schedule()

        def stop(self):
            self.running = False
            self.start_btn.config(state=tk.NORMAL)
            self.stop_btn.config(state=tk.DISABLED)
            self.footer_var.set("Stopped")

        def _schedule(self):
            if self.running:
                self.root.after(self.interval_ms, self._tick)

        def _tick(self):
            try:
                t1, t2, t3 = self.sensor.read_all()
                for i, t in enumerate((t1, t2, t3)):
                    self.readout_vars[i].set(f"{t:.1f} °C")
                self.footer_var.set(datetime.now().strftime("%H:%M:%S"))
            except Exception as e:
                self.footer_var.set(f"Read error: {e}")
            finally:
                self._schedule()

# ------------------------------- Headless mode ------------------------------- #
@dataclass
class HeadlessConfig:
    interval_ms: int = 1000
    duration_s: Optional[int] = None
    log_path: Optional[str] = None


def run_headless(cfg: HeadlessConfig, sensor: Sensor) -> None:
    writer = None
    f = None
    if cfg.log_path:
        f = open(cfg.log_path, "w", newline="")
        writer = csv.writer(f)
        writer.writerow(["timestamp_iso", "ch1_c", "ch2_c", "ch3_c"])

    stop = {"flag": False}
    def _sigint(_s, _f):
        stop["flag"] = True
    signal.signal(signal.SIGINT, _sigint)

    next_deadline = time.time()
    end_at = time.time() + cfg.duration_s if cfg.duration_s else None

    print("timestamp, ch1_c, ch2_c, ch3_c")
    while not stop["flag"]:
        now = datetime.now()
        try:
            t1, t2, t3 = sensor.read_all()
        except Exception as e:
            print(f"Read error: {e}", file=sys.stderr)
            break
        print(f"{now.isoformat()}, {t1:.2f}, {t2:.2f}, {t3:.2f}")
        if writer:
            writer.writerow([now.isoformat(), f"{t1:.2f}", f"{t2:.2f}", f"{t3:.2f}"])

        if end_at and time.time() >= end_at:
            break
        next_deadline += max(0.05, cfg.interval_ms / 1000.0)
        time.sleep(max(0.0, next_deadline - time.time()))

    if f:
        f.flush(); f.close()

# --------------------------------- CLI / Main -------------------------------- #

def parse_args(argv: Optional[Iterable[str]] = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="3-channel thermocouple monitor (current values only)")
    p.add_argument("--no-gui", action="store_true", help="Force headless CLI mode")
    p.add_argument("--interval-ms", type=int, default=1000, help="Polling interval in milliseconds")
    p.add_argument("--serial-port", type=str, default=None, help="Serial port of Pico (e.g., /dev/ttyACM0, COM3)")
    p.add_argument("--baud", type=int, default=115200, help="Serial baud rate")
    p.add_argument("--log", type=str, default=None, help="CSV path (headless only)")
    p.add_argument("--duration", type=int, default=None, help="Duration in seconds (headless only)")
    p.add_argument("--run-tests", action="store_true", help="Run built-in tests and exit")
    return p.parse_args(argv)


def main(argv: Optional[Iterable[str]] = None) -> int:
    args = parse_args(argv)

    if args.run_tests:
        return _run_tests()

    sensor = make_sensor(args)

    if (not args.no_gui) and GUI_AVAILABLE:
        root = tk.Tk()
        try:
            style = ttk.Style(); style.theme_use('clam')
        except Exception:
            pass
        app = MinimalGUI(root, args)  # type: ignore[name-defined]
        root.mainloop()
        return 0

    # Headless
    if not GUI_AVAILABLE and _tk_error:
        print(f"[info] GUI disabled: {_tk_error}")
    cfg = HeadlessConfig(interval_ms=max(50, args.interval_ms), duration_s=args.duration, log_path=args.log)
    run_headless(cfg, sensor)
    return 0

# ----------------------------------- Tests ----------------------------------- #
import unittest
import tempfile

class ThermocoupleTests(unittest.TestCase):
    def setUp(self):
        random.seed(1234)

    def test_simulated_returns_three_floats(self):
        s = SimulatedThermocouples()
        t = s.read_all()
        self.assertEqual(len(t), 3)
        for v in t:
            self.assertIsInstance(v, float)

    def test_headless_csv_write(self):
        s = SimulatedThermocouples()
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "testlog.csv")
            cfg = HeadlessConfig(interval_ms=10, duration_s=1, log_path=path)
            run_headless(cfg, s)
            self.assertTrue(os.path.exists(path))
            with open(path, "r") as f:
                lines = [ln.strip() for ln in f if ln.strip()]
            self.assertGreaterEqual(len(lines), 2)
            self.assertTrue(lines[0].startswith("timestamp_iso"))

    def test_argparse_defaults(self):
        ns = parse_args([])
        self.assertEqual(ns.interval_ms, 1000)
        self.assertFalse(ns.no_gui)
        self.assertEqual(ns.baud, 115200)

    def test_serial_parser(self):
        ns = parse_args(["--serial-port", "COM3", "--baud", "9600"])
        self.assertEqual(ns.serial_port, "COM3")
        self.assertEqual(ns.baud, 9600)


def _run_tests() -> int:
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(ThermocoupleTests)
    res = unittest.TextTestRunner(verbosity=2).run(suite)
    return 0 if res.wasSuccessful() else 1

# ---------------------------------- Entrypoint -------------------------------- #
if __name__ == "__main__":
    raise SystemExit(main())
