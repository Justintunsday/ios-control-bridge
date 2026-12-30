"""ReminderKit adapter for system Reminders.

EventKit on this device exposed zero reminder lists while ReminderKit's private
REMStore correctly returned the account and the user's Reminders list, so this
adapter uses the private framework through a signed helper.
"""
from pathlib import Path
import json
import os
import subprocess
from uuid import UUID

from .bootstrap import resolve_helper
from .device import ios_version
from .result import EXIT_CODES, result
from .runtime_policy import (VERIFIED_BUILD, annotate_diagnostic_result,
                             check_private_api_build, subprocess_env_for_helper)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
NATIVE_SCHEMA = "ios-control-bridge.reminders.v1"
NATIVE_SOURCE = "ReminderKit.REMStore"
HELPER_TIMEOUT_SECONDS = 12


def helper_path():
    return resolve_helper("ICB_REMINDERS_HELPER", "icb-reminders", PROJECT_ROOT)


def _gate(operation, request_id):
    version = ios_version()
    gate, diagnostic = check_private_api_build(operation, version, request_id, service="reminders")
    if gate:
        return gate, version, False
    if not helper_path().is_file():
        return result(operation, "unavailable", reason="native_helper_missing", request_id=request_id), version, False
    return None, version, diagnostic


def _invoke(arguments, operation, request_id, *, version=None, diagnostic=False):
    kwargs = {"capture_output": True, "text": True, "timeout": HELPER_TIMEOUT_SECONDS, "check": False}
    if diagnostic:
        kwargs["env"] = subprocess_env_for_helper(version, "reminders")
    try:
        completed = subprocess.run([str(helper_path())] + arguments, **kwargs)
    except subprocess.TimeoutExpired:
        return None, result(operation, "unavailable", reason="native_process_timeout", request_id=request_id)
    except OSError:
        return None, result(operation, "unavailable", reason="native_process_unavailable", request_id=request_id)
    if len(completed.stdout.encode("utf8")) > 524288:
        return None, result(operation, "partial", reason="native_output_limit", request_id=request_id)
    try:
        payload = json.loads(completed.stdout)
    except (TypeError, ValueError):
        return None, result(operation, "error", reason="invalid_native_json", request_id=request_id)
    if not isinstance(payload, dict) or payload.get("schema") != NATIVE_SCHEMA:
        return None, result(operation, "error", reason="native_schema_mismatch", request_id=request_id)
    if payload.get("source") != NATIVE_SOURCE:
        return None, result(operation, "error", reason="native_source_mismatch", request_id=request_id)
    if payload.get("status") not in EXIT_CODES:
        return None, result(operation, "error", reason="native_status_invalid", request_id=request_id)
    if completed.returncode != EXIT_CODES[payload["status"]]:
        return None, result(operation, "error", reason="native_exit_status_mismatch", request_id=request_id)
    return payload, None


def _failed(operation, payload, request_id):
    return result(operation, payload["status"], data=payload, reason=payload.get("reason"),
                  request_id=request_id, complete=False)


def _uuid(params, key, request_id):
    value = params.get(key)
    if not isinstance(value, str):
        return None, result("reminders", "error", reason="invalid_" + key, request_id=request_id)
    try:
        return str(UUID(value)).upper(), None
    except (TypeError, ValueError, AttributeError):
        return None, result("reminders", "error", reason="invalid_" + key, request_id=request_id)


def _title(params, request_id):
    value = params.get("title")
    if not isinstance(value, str) or not 1 <= len(value) <= 128:
        return None, result("reminders", "error", reason="invalid_title", request_id=request_id)
    return value, None


def _finish(output, version, diagnostic):
    return annotate_diagnostic_result(output, version, service="reminders") if diagnostic else output


def list_lists(params, request_id=None):
    operation = "reminders.lists"
    if params:
        return result(operation, "error", reason="unknown_parameters", request_id=request_id)
    gate, version, diagnostic = _gate(operation, request_id)
    if gate:
        return gate
    payload, failure = _invoke(["lists"], operation, request_id, version=version, diagnostic=diagnostic)
    if failure:
        return _finish(failure, version, diagnostic)
    if payload["status"] != "verified":
        return _finish(_failed(operation, payload, request_id), version, diagnostic)
    if not isinstance(payload.get("lists"), list):
        return _finish(result(operation, "error", reason="native_lists_invalid", request_id=request_id), version, diagnostic)
    return _finish(result(operation, "verified", data=payload, source=NATIVE_SOURCE,
                          request_id=request_id, complete=True), version, diagnostic)


def list_reminders(params, request_id=None):
    operation = "reminders.list"
    extra = set(params) - {"list_id"}
    if extra:
        return result(operation, "error", reason="unknown_parameters", request_id=request_id)
    identifier, failure = _uuid(params, "list_id", request_id)
    if failure:
        failure["operation"] = operation
        return failure
    gate, version, diagnostic = _gate(operation, request_id)
    if gate:
        return gate
    payload, failure = _invoke(["list", identifier], operation, request_id, version=version, diagnostic=diagnostic)
    if failure:
        return _finish(failure, version, diagnostic)
    if payload["status"] != "verified":
        return _finish(_failed(operation, payload, request_id), version, diagnostic)
    if not isinstance(payload.get("reminders"), list):
        return _finish(result(operation, "error", reason="native_reminders_invalid", request_id=request_id), version, diagnostic)
    return _finish(result(operation, "verified", data=payload, source=NATIVE_SOURCE,
                          request_id=request_id, complete=True), version, diagnostic)


def create_reminder(params, request_id=None):
    operation = "reminders.create"
    extra = set(params) - {"list_id", "title"}
    if extra:
        return result(operation, "error", reason="unknown_parameters", request_id=request_id)
    identifier, failure = _uuid(params, "list_id", request_id)
    if failure:
        failure["operation"] = operation
        return failure
    title, failure = _title(params, request_id)
    if failure:
        failure["operation"] = operation
        return failure
    gate, version, diagnostic = _gate(operation, request_id)
    if gate:
        return gate
    payload, failure = _invoke(["create", identifier, title], operation, request_id, version=version, diagnostic=diagnostic)
    if failure:
        return _finish(failure, version, diagnostic)
    if payload["status"] != "verified":
        return _finish(_failed(operation, payload, request_id), version, diagnostic)
    reminder = payload.get("reminder")
    if (not isinstance(reminder, dict) or reminder.get("title") != title
            or reminder.get("list_id") != identifier or not reminder.get("id")
            or payload.get("created_id") != reminder.get("id")):
        return _finish(result(operation, "partial", data=payload, reason="readback_mismatch",
                              request_id=request_id, complete=False), version, diagnostic)
    return _finish(result(operation, "verified", data=payload, source=NATIVE_SOURCE,
                          request_id=request_id, complete=True), version, diagnostic)


def update_reminder(params, request_id=None):
    operation = "reminders.update"
    extra = set(params) - {"reminder_id", "title"}
    if extra:
        return result(operation, "error", reason="unknown_parameters", request_id=request_id)
    identifier, failure = _uuid(params, "reminder_id", request_id)
    if failure:
        failure["operation"] = operation
        return failure
    title, failure = _title(params, request_id)
    if failure:
        failure["operation"] = operation
        return failure
    gate, version, diagnostic = _gate(operation, request_id)
    if gate:
        return gate
    payload, failure = _invoke(["update", identifier, title], operation, request_id, version=version, diagnostic=diagnostic)
    if failure:
        return _finish(failure, version, diagnostic)
    if payload["status"] != "verified":
        return _finish(_failed(operation, payload, request_id), version, diagnostic)
    reminder = payload.get("reminder")
    if not isinstance(reminder, dict) or reminder.get("id") != identifier or reminder.get("title") != title:
        return _finish(result(operation, "partial", data=payload, reason="readback_mismatch",
                              request_id=request_id, complete=False), version, diagnostic)
    return _finish(result(operation, "verified", data=payload, source=NATIVE_SOURCE,
                          request_id=request_id, complete=True), version, diagnostic)


def complete_reminder(params, request_id=None):
    operation = "reminders.complete"
    extra = set(params) - {"reminder_id"}
    if extra:
        return result(operation, "error", reason="unknown_parameters", request_id=request_id)
    identifier, failure = _uuid(params, "reminder_id", request_id)
    if failure:
        failure["operation"] = operation
        return failure
    gate, version, diagnostic = _gate(operation, request_id)
    if gate:
        return gate
    payload, failure = _invoke(["complete", identifier], operation, request_id, version=version, diagnostic=diagnostic)
    if failure:
        return _finish(failure, version, diagnostic)
    if payload["status"] != "verified":
        return _finish(_failed(operation, payload, request_id), version, diagnostic)
    reminder = payload.get("reminder")
    if not isinstance(reminder, dict) or reminder.get("id") != identifier or reminder.get("completed") is not True:
        return _finish(result(operation, "partial", data=payload, reason="readback_mismatch",
                              request_id=request_id, complete=False), version, diagnostic)
    return _finish(result(operation, "verified", data=payload, source=NATIVE_SOURCE,
                          request_id=request_id, complete=True), version, diagnostic)


def delete_reminder(params, request_id=None):
    operation = "reminders.delete"
    extra = set(params) - {"reminder_id"}
    if extra:
        return result(operation, "error", reason="unknown_parameters", request_id=request_id)
    identifier, failure = _uuid(params, "reminder_id", request_id)
    if failure:
        failure["operation"] = operation
        return failure
    gate, version, diagnostic = _gate(operation, request_id)
    if gate:
        return gate
    payload, failure = _invoke(["delete", identifier], operation, request_id, version=version, diagnostic=diagnostic)
    if failure:
        return _finish(failure, version, diagnostic)
    if payload["status"] != "verified":
        return _finish(_failed(operation, payload, request_id), version, diagnostic)
    if (payload.get("deleted") is not True or payload.get("reminder_id") != identifier
            or payload.get("readback_complete") is not True):
        return _finish(result(operation, "error", reason="native_delete_inconsistent", request_id=request_id), version, diagnostic)
    return _finish(result(operation, "verified", data=payload, source=NATIVE_SOURCE,
                          request_id=request_id, complete=True), version, diagnostic)
