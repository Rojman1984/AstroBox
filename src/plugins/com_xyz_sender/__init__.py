# coding=utf-8
__author__ = "AstroPrint Product Team <product@astroprint.com>"
__license__ = "GNU Affero General Public License http://www.gnu.org/licenses/agpl.html"
__copyright__ = (
    "Copyright (C) 2026 3DaGoGo, Inc - Released under terms of the AGPLv3 "
    "License"
)

import threading
import time
from typing import Dict, Optional

from astroprint.plugin import Plugin
from astroprint.printer.manager import printerManager


class XYZSenderPlugin(Plugin):
    DEFAULT_POLL_INTERVAL_S = 5.0
    SLOW_POLL_INTERVAL_S = 60.0

    def initialize(self) -> None:
        self._poll_interval_s = self.DEFAULT_POLL_INTERVAL_S
        self._slow_poll_interval_s = self.SLOW_POLL_INTERVAL_S
        self._poll_thread = None
        self._stop_event = threading.Event()
        self._running = False
        self._last_snapshot = {}
        self._last_error = None
        self._last_updated = None
        self._last_slow_poll = 0.0

    def start_polling(self, interval_s: Optional[float] = None) -> None:
        if interval_s:
            self._poll_interval_s = max(1.0, float(interval_s))
        if self._running:
            return
        self._stop_event.clear()
        self._poll_thread = threading.Thread(
            target=self._poll_loop, name="XYZSenderPoller", daemon=True
        )
        self._running = True
        self._poll_thread.start()

    def stop_polling(self) -> None:
        if not self._running:
            return
        self._stop_event.set()
        if self._poll_thread:
            self._poll_thread.join(1.0)
        self._running = False

    def get_status(self) -> Dict[str, object]:
        return {
            "running": self._running,
            "interval_s": self._poll_interval_s,
            "last_updated": self._last_updated,
            "last_error": self._last_error,
            "snapshot": self._last_snapshot,
        }

    def _poll_loop(self) -> None:
        while not self._stop_event.is_set():
            start = time.time()
            try:
                snapshot = self._poll_once()
                if snapshot is not None:
                    self._last_snapshot = snapshot
                    self._last_updated = int(time.time())
                    self._last_error = None
            except Exception as exc:
                self._last_error = str(exc)

            sleep_for = self._poll_interval_s - (time.time() - start)
            if sleep_for > 0:
                self._stop_event.wait(sleep_for)

    def _poll_once(self) -> Optional[Dict[str, object]]:
        pm = printerManager()
        if not pm.isOperational():
            return {
                "status": "not_operational",
                "queries": {},
            }

        plugin = getattr(pm, "_plugin", None)
        if not plugin or not hasattr(plugin, "send_xyz_query"):
            return {
                "status": "unsupported_driver",
                "queries": {},
            }

        if hasattr(plugin, "is_uploading") and plugin.is_uploading():
            return {
                "status": "uploading",
                "queries": {},
            }

        queries = {}
        for key in ["b", "t", "d", "e", "f", "j"]:
            response = plugin.send_xyz_query(f"XYZv3/query={key}")
            queries[key] = self._parse_response(response)

        now = time.time()
        if now - self._last_slow_poll >= self._slow_poll_interval_s:
            for key in ["i", "p", "o"]:
                response = plugin.send_xyz_query(f"XYZv3/query={key}")
                queries[key] = self._parse_response(response)
            self._last_slow_poll = now

        return {
            "status": "ok",
            "queries": queries,
        }

    def _parse_response(self, response: Optional[str]) -> Dict[str, object]:
        if not response:
            return {"raw": None}

        line = response.strip()
        if ":" not in line:
            return {"raw": line}

        key, value = line.split(":", 1)
        return {
            "key": key,
            "raw": line,
            "value": value,
            "values": self._parse_values(value),
        }

    def _parse_values(self, value: str):
        parts = [p for p in value.split(",") if p != ""]
        parsed = []
        for part in parts:
            try:
                parsed.append(int(part))
            except ValueError:
                parsed.append(part)
        return parsed


__plugin_instance__ = XYZSenderPlugin()
