"""Argument schemas for direct service discovery. Adapters validate every call."""

TEXT = {"type": "string", "minLength": 1}
BOOL = {"type": "boolean"}
DATE = {"type": "string", "format": "date-time", "description": "ISO 8601 date and time with a timezone offset"}
PATH = {"type": "string", "description": "Explicit absolute path on the iPhone"}
URL = {"type": "string", "format": "uri"}


def integer(minimum, maximum=None):
    schema = {"type": "integer", "minimum": minimum}
    if maximum is not None:
        schema["maximum"] = maximum
    return schema


def choice(*values):
    return {"type": "string", "enum": list(values)}


def arguments(*required, **properties):
    return {"type": "object", "properties": properties, "required": list(required),
            "additionalProperties": False}


ALARM_TIME = {"hour": integer(0, 23), "minute": integer(0, 59)}
CALENDAR_RANGE = {"calendar_id": TEXT, "start": DATE, "end": DATE}
WEATHER = {
    "latitude": {"type": "number", "minimum": -90, "maximum": 90},
    "longitude": {"type": "number", "minimum": -180, "maximum": 180},
    "units": choice("metric", "imperial"), "timezone": TEXT,
}
APP_ID = {"anyOf": [TEXT, integer(1)]}
APP_VERIFY = {"bundle_id": TEXT, "verify_timeout_ms": integer(0, 120000)}
APP_INSTALL = {**APP_VERIFY, "replace": BOOL, "sha256": {"type": "string", "pattern": "^[0-9A-Fa-f]{64}$"},
               "max_bytes": integer(1), "installer": choice("system", "trollstore")}

INPUTS = {
    "device.info": arguments(),
    "activities.get": arguments("activity_id", activity_id=TEXT, timeout_ms=integer(1, 15000), diagnostics=BOOL),
    "activities.watch": arguments("activity_id", activity_id=TEXT, duration_ms=integer(1000, 30000),
                                  interval_ms=integer(500, 5000), timeout_ms=integer(500, 5000),
                                  stop_on_change=BOOL),
    "settings.get": arguments("setting", setting=choice(
        "volume", "brightness", "low_power", "orientation_lock", "wifi", "airplane", "bluetooth",
    )),
    "settings.set": arguments("setting", "value", setting=choice(
        "volume", "brightness", "low_power", "orientation_lock",
    ), value={"anyOf": [{"type": "number", "minimum": 0, "maximum": 1}, BOOL]}),
    "siri.language.get": arguments(),
    "siri.language.set": arguments("language_code", language_code=choice("zh-CN", "en-US")),
    "alarms.list": arguments(),
    "alarms.create": arguments("hour", "minute", title=TEXT, **ALARM_TIME),
    "alarms.update": arguments("alarm_id", alarm_id=TEXT, title=TEXT, **ALARM_TIME),
    "alarms.set_enabled": arguments("alarm_id", "enabled", alarm_id=TEXT, enabled=BOOL),
    "alarms.delete": arguments("alarm_id", alarm_id=TEXT),
    "calendar.list": arguments(),
    "calendar.create": arguments("title", title=TEXT, source_id=TEXT),
    "calendar.delete": arguments("calendar_id", calendar_id=TEXT),
    "calendar.events": arguments("calendar_id", "start", "end", **CALENDAR_RANGE,
                                 limit=integer(1, 500), offset=integer(0, 100000)),
    "calendar.event_create": arguments("calendar_id", "title", "start", "end", **CALENDAR_RANGE,
                                       title=TEXT, notes={"type": "string"}),
    "calendar.event_delete": arguments("event_id", event_id=TEXT),
    "reminders.lists": arguments(),
    "reminders.list": arguments("list_id", list_id=TEXT),
    "reminders.create": arguments("list_id", "title", list_id=TEXT, title=TEXT),
    "reminders.update": arguments("reminder_id", "title", reminder_id=TEXT, title=TEXT),
    "reminders.complete": arguments("reminder_id", reminder_id=TEXT),
    "reminders.delete": arguments("reminder_id", reminder_id=TEXT),
    "browser.search": arguments("query", query=TEXT, limit=integer(1, 20)),
    "browser.read": arguments("url", url=URL, max_chars=integer(100, 100000)),
    "browser.open": arguments("url", url=URL),
    "weather.current": arguments("latitude", "longitude", **WEATHER),
    "weather.forecast": arguments("latitude", "longitude", **WEATHER, days=integer(1, 7)),
    "files.list": arguments("path", path=PATH, limit=integer(1, 500), include_hidden=BOOL),
    "files.search": arguments("path", "query", path=PATH, query=TEXT, limit=integer(1, 200),
                              max_depth=integer(1, 10), include_hidden=BOOL),
    "files.read": arguments("path", path=PATH, max_bytes=integer(1, 1048576)),
    "apps.list": arguments(query={"type": "string"}, include_system=BOOL,
                           limit=integer(1, 500), offset=integer(0, 100000)),
    "apps.get": arguments("bundle_id", bundle_id=TEXT),
    "apps.store_info": arguments(app_id=APP_ID, url=URL),
    "apps.install": arguments("path", path=PATH, **APP_INSTALL),
    "apps.download": arguments("source", source=choice("ipa", "app_store"), app_id=APP_ID, url=URL,
                               download_timeout_ms=integer(1000, 600000), **APP_INSTALL),
    "apps.uninstall": arguments("bundle_id", **APP_VERIFY, installer=choice("system", "trollstore")),
}

# Candidate direct settings observed on codex/direct-ios-settings (unverified on iOS 26).
PLANNED_IOS26_SETTINGS_PROBES = ("voiceover", "flashlight")
