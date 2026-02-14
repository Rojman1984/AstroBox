# coding=utf-8
__author__ = "AstroPrint Product Team <product@astroprint.com>"
__license__ = "GNU Affero General Public License http://www.gnu.org/licenses/agpl.html"
__copyright__ = (
    "Copyright (C) 2026 3DaGoGo, Inc - Released under terms of the AGPLv3 "
    "License"
)

import os
import struct
import threading
import time
from typing import Dict, Optional, Tuple

import serial
from serial.tools import list_ports

from astroprint.plugin import Plugin, PrinterCommsService, PrinterState, SystemEvent
from astroprint.printfiles.gcode import PrintFileManagerGcode


class MiniMoverV3Plugin(Plugin, PrinterCommsService):
    DEVICE_VID = 0x11F1
    DEVICE_PID = 0x2519
    DEFAULT_BAUDRATE = 115200
    CHUNK_SIZE = 8192
    QUERY_TIMEOUT_MS = 5000
    CONFIG_TIMEOUT_MS = 2000
    ACTION_TIMEOUT_MS = 500
    UPLOAD_OK_TIMEOUT_MS = 5000

    def initialize(self) -> None:
        self._serial = None
        self._serial_lock = threading.Lock()
        self._comm = False
        self._preheating = False
        self._current_port = None
        self._current_baudrate = None
        self._upload_thread = None
        self._last_response = None

    def initPrinterCommsService(self, printerManager) -> None:
        super(MiniMoverV3Plugin, self).initPrinterCommsService(printerManager)

    def connect(self, port: Optional[str] = None, baudrate: Optional[int] = None) -> bool:
        if self._comm:
            return True

        self._changePrinterState(PrinterState.STATE_CONNECTING)

        port = port or self._detect_port()
        baudrate = baudrate or self.DEFAULT_BAUDRATE

        if not port:
            self._logger.error("XYZv3 device not detected for VID/PID %s/%s", self.DEVICE_VID, self.DEVICE_PID)
            self._changePrinterState(PrinterState.STATE_CLOSED_WITH_ERROR)
            return False

        try:
            self._serial = serial.Serial(
                port,
                baudrate,
                timeout=self.ACTION_TIMEOUT_MS / 1000.0,
                write_timeout=self.ACTION_TIMEOUT_MS / 1000.0,
            )
            self._current_port = port
            self._current_baudrate = baudrate
            self._comm = True

            self._send_text_command("XYZv3/query=a", expect_response=True)

            self._changePrinterState(
                PrinterState.STATE_OPERATIONAL
                if self._printerManager.isBedClear
                else PrinterState.STATE_NOT_READY_TO_PRINT
            )
            return True
        except Exception:
            self._logger.exception("Failed to connect to XYZv3 device on %s", port)
            self._close_serial()
            self._changePrinterState(PrinterState.STATE_CLOSED_WITH_ERROR)
            return False

    def disconnect(self) -> bool:
        if self._comm:
            self._close_serial()
            self._changePrinterState(PrinterState.STATE_CLOSED)
        return True

    def startPrint(self) -> None:
        if not self._printerManager.selectedFile:
            raise RuntimeError("No file selected for printing")

        if self._upload_thread and self._upload_thread.is_alive():
            raise RuntimeError("A print upload is already in progress")

        self._upload_thread = threading.Thread(
            target=self._upload_and_start, name="MiniMoverV3Upload", daemon=True
        )
        self._upload_thread.start()

    def executeCancelCommands(self, disableMotorsAndHeater: bool) -> None:
        if self.paused:
            self.setPaused(False)

        self._send_text_command("M0", expect_response=False)
        self._send_text_command("G90", expect_response=False)
        self._send_text_command("G1 Z120", expect_response=False)

        if disableMotorsAndHeater:
            self.disableMotorsAndHeater()

        time.sleep(1)
        self._changePrinterState(
            PrinterState.STATE_OPERATIONAL
            if self._printerManager.isBedClear
            else PrinterState.STATE_NOT_READY_TO_PRINT
        )

    def disableMotorsAndHeater(self) -> None:
        self._send_text_command("M104 S0", expect_response=False)
        self._send_text_command("M140 S0", expect_response=False)
        self._send_text_command("M84", expect_response=False)

    def jog(self, axis: str, amount: float) -> None:
        axis = axis.lower()
        if axis not in {"x", "y", "z"}:
            return
        self._send_text_command(f"G91", expect_response=False)
        self._send_text_command(f"G1 {axis.upper()}{amount}", expect_response=False)
        self._send_text_command("G90", expect_response=False)

    def home(self, axes) -> None:
        if not axes:
            return
        axes_str = " ".join(axis.upper() for axis in axes)
        self._send_text_command(f"G28 {axes_str}", expect_response=False)

    def fan(self, tool: int, speed: int) -> None:
        pwm = max(0, min(255, int(speed)))
        self._send_text_command(f"M106 S{pwm}", expect_response=False)

    def extrude(self, tool: int, amount: float, speed: Optional[float] = None) -> None:
        if speed is None:
            self._send_text_command(f"G1 E{amount}", expect_response=False)
        else:
            feed = int(speed * 60)
            self._send_text_command(f"G1 E{amount} F{feed}", expect_response=False)

    def changeTool(self, tool: int) -> None:
        self._send_text_command(f"T{int(tool)}", expect_response=False)
        self.onToolChanged(tool)

    def sendCommand(self, command: str) -> None:
        self._send_text_command(command, expect_response=False)

    def send_xyz_query(self, command: str) -> Optional[str]:
        return self._send_text_command(command, expect_response=True)

    def is_uploading(self) -> bool:
        return bool(self._upload_thread and self._upload_thread.is_alive())

    def setTemperature(self, type: str, value: int) -> None:
        if type.startswith("tool"):
            self._send_text_command(f"M104 S{int(value)}", expect_response=False)
        elif type == "bed":
            self._send_text_command(f"M140 S{int(value)}", expect_response=False)

    def setPaused(self, paused: bool) -> None:
        current_file = self._printerManager.selectedFile
        print_file_info = {
            "file": current_file["filename"],
            "filename": os.path.basename(current_file["filename"]),
            "origin": current_file["origin"],
        }

        if paused:
            self._send_text_command("M25", expect_response=False)
            self._changePrinterState(PrinterState.STATE_PAUSED)
            self.fireSystemEvent(SystemEvent.PRINT_PAUSED, print_file_info)
        else:
            self._send_text_command("M24", expect_response=False)
            self._changePrinterState(PrinterState.STATE_PRINTING)
            self.fireSystemEvent(SystemEvent.PRINT_RESUMED, print_file_info)

    def serialLoggingChanged(self) -> None:
        pass

    @property
    def ports(self) -> Dict[str, str]:
        ports = {}
        for port in list_ports.comports():
            if port.vid == self.DEVICE_VID and port.pid == self.DEVICE_PID:
                ports[port.device] = port.description
        return ports

    @property
    def baudRates(self):
        return [self.DEFAULT_BAUDRATE]

    @property
    def currentConnection(self) -> Tuple[Optional[str], Optional[int]]:
        if self._comm:
            return self._current_port, self._current_baudrate
        return None, None

    @property
    def settingsProperties(self) -> Dict[str, bool]:
        return {"customCancelCommands": True}

    @property
    def fileManagerClass(self):
        return PrintFileManagerGcode

    @property
    def allowTerminal(self) -> bool:
        return True

    @property
    def connected(self) -> bool:
        return bool(self._comm and self._serial and self._serial.is_open)

    @property
    def preHeating(self) -> bool:
        return self._preheating

    @property
    def printProgress(self):
        return None

    @property
    def printFilePosition(self):
        return None

    def _upload_and_start(self) -> None:
        try:
            current_file = self._printerManager.selectedFile
            file_path = current_file["filename"]

            self._changePrinterState(PrinterState.STATE_TRANSFERING_FILE)
            self._binary_upload_routine(file_path)

            self._printerManager.set_bed_clear(False)
            self._changePrinterState(PrinterState.STATE_PRINTING)

            data = self._printerManager.getFileInfo(file_path)
            self.fireSystemEvent(SystemEvent.PRINT_STARTED, data)
        except Exception:
            self._logger.exception("XYZv3 print upload failed")
            self._changePrinterState(PrinterState.STATE_ERROR)
            self.reportPrintJobFailed()

    def _binary_upload_routine(self, file_path: str) -> None:
        file_size = os.path.getsize(file_path)
        upload_name = "temp.gcode"

        init_command = f"XYZv3/upload={upload_name},{file_size}"
        self._send_text_command(init_command, expect_response=False, terminator="\n")
        if not self._wait_for_ok(self.UPLOAD_OK_TIMEOUT_MS):
            raise RuntimeError("Printer did not acknowledge upload init")

        index = 0
        with open(file_path, "rb") as handle:
            while True:
                data = handle.read(self.CHUNK_SIZE)
                if not data:
                    break

                size = len(data)
                header = struct.pack(">II", index, size)
                trailer = struct.pack(">I", 0)
                frame = header + data + trailer
                self._write_frame(frame)

                if not self._wait_for_ok(self.UPLOAD_OK_TIMEOUT_MS):
                    raise RuntimeError(f"Printer did not acknowledge block {index}")

                index += 1

        self._send_text_command("XYZv3/uploadDidFinish", expect_response=False, terminator=None)
        if not self._wait_for_ok(self.UPLOAD_OK_TIMEOUT_MS):
            raise RuntimeError("Printer did not acknowledge upload completion")

    def _write_frame(self, payload: bytes) -> None:
        if not self._serial:
            raise RuntimeError("Serial connection is not available")
        with self._serial_lock:
            self._serial.write(payload)
            self._serial.flush()

    def _send_text_command(
        self, command: str, expect_response: bool, terminator: Optional[str] = "$"
    ) -> Optional[str]:
        if not self._serial:
            raise RuntimeError("Serial connection is not available")

        if terminator is None:
            payload = command.encode("ascii")
        else:
            command = command.rstrip("$")
            payload = f"{command}{terminator}".encode("ascii")

        timeout_ms = self._timeout_for_command(command)
        with self._serial_lock:
            previous_timeout = self._serial.timeout
            previous_write_timeout = self._serial.write_timeout
            self._serial.timeout = timeout_ms / 1000.0
            self._serial.write_timeout = timeout_ms / 1000.0

            self._serial.write(payload)
            self._serial.flush()

            response = None
            if expect_response:
                response = self._read_response()
                self._last_response = response

            self._serial.timeout = previous_timeout
            self._serial.write_timeout = previous_write_timeout

        return response

    def _read_response(self) -> Optional[str]:
        if not self._serial:
            return None

        chunks = []
        while True:
            chunk = self._serial.read(1)
            if not chunk:
                break
            if chunk in {b"$", b"\n"}:
                break
            chunks.append(chunk)

        if not chunks:
            return None
        return b"".join(chunks).decode("ascii", errors="ignore")

    def _wait_for_ok(self, timeout_ms: int) -> bool:
        if not self._serial:
            return False

        end_time = time.time() + (timeout_ms / 1000.0)
        buffer = ""

        while time.time() < end_time:
            chunk = self._serial.read(1)
            if not chunk:
                continue
            try:
                buffer += chunk.decode("ascii", errors="ignore")
            except Exception:
                continue

            if "\n" in buffer or "$" in buffer:
                parts = buffer.replace("$", "\n").split("\n")
                for line in parts[:-1]:
                    line = line.strip().lower()
                    if line == "ok":
                        return True
                    if line.startswith("e0") or line.startswith("e1"):
                        return False
                buffer = parts[-1]

        return False

    def _timeout_for_command(self, command: str) -> int:
        if command.startswith("XYZv3/query=a"):
            return self.QUERY_TIMEOUT_MS
        if command.startswith("XYZv3/query="):
            return self.CONFIG_TIMEOUT_MS
        if command.startswith("XYZv3/config="):
            return self.CONFIG_TIMEOUT_MS
        if command.startswith("XYZv3/action="):
            return self.ACTION_TIMEOUT_MS
        if command.startswith("XYZv3/upload=") or command.startswith("XYZv3/firmware="):
            return self.UPLOAD_OK_TIMEOUT_MS
        if command.startswith("XYZv3/uploadDidFinish"):
            return self.UPLOAD_OK_TIMEOUT_MS
        return self.ACTION_TIMEOUT_MS

    def _detect_port(self) -> Optional[str]:
        for port in list_ports.comports():
            if port.vid == self.DEVICE_VID and port.pid == self.DEVICE_PID:
                return port.device
        return None

    def _close_serial(self) -> None:
        if self._serial:
            try:
                if self._serial.is_open:
                    self._serial.close()
            finally:
                self._serial = None
        self._comm = False
        self._current_port = None
        self._current_baudrate = None


__plugin_instance__ = MiniMoverV3Plugin()
