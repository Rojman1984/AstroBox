# coding=utf-8
__author__ = "AstroPrint Product Team <product@astroprint.com>"
__license__ = "GNU Affero General Public License http://www.gnu.org/licenses/agpl.html"

from flask import jsonify, request, make_response

from octoprint.server import restricted_access
from octoprint.server.api import api

from astroprint.plugin import pluginManager


PLUGIN_ID = "com.xyz.sender"


def _get_sender():
    return pluginManager().getPlugin(PLUGIN_ID)


@api.route("/xyz/sender", methods=["GET"])
@restricted_access
def xyz_sender_status():
    sender = _get_sender()
    if not sender:
        return make_response("XYZ sender plugin not available", 404)

    return jsonify(sender.get_status())


@api.route("/xyz/sender/start", methods=["POST"])
@restricted_access
def xyz_sender_start():
    sender = _get_sender()
    if not sender:
        return make_response("XYZ sender plugin not available", 404)

    data = request.json or {}
    interval_s = data.get("interval_s")
    sender.start_polling(interval_s)

    return jsonify(sender.get_status())


@api.route("/xyz/sender/stop", methods=["POST"])
@restricted_access
def xyz_sender_stop():
    sender = _get_sender()
    if not sender:
        return make_response("XYZ sender plugin not available", 404)

    sender.stop_polling()

    return jsonify(sender.get_status())
