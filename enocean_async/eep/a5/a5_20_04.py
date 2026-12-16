"""A5-20-04: Heating radiator valve actuating drive with feed and room temperature measurement,
local set point control and display (BI-DIR).

The actuator wakes up, reports its status and listens briefly for a command from the controller,
which carries a valve position and a set point for its display together. This profile reads the
status; the commands follow once they were tried on a device.

Status: DB3 the current valve position; DB2 the feed temperature (20 to 80 °C) or the set point
chosen on the device (10 to 30 °C), as DB0.1 (TS) says; DB1 the room temperature (10 to 30 °C) or,
if DB0.0 (FL) is set, a failure code; DB0.7 (MST) set when the temperature measurements are
switched off, DB0.6 a status request, DB0.2 set when the buttons on the device are locked.

An Eltako FKS-B, captured on 2026-12-16, not mounted on a valve and reporting failure 36: it
teaches in by 4BS teach-in variation 3 with the manufacturer ID of Eurotronic; it sends DB2 as 0
when the feed temperature is selected, and its manual names one internal sensor, for the room
temperature, so it seems to have no feed temperature sensor; it sends a status that no command
answered again about 0.5 s later; and it took the set point of a command as the set point it
reports.

Reference: EnOcean Equipment Profiles 2.6.8, A5-20-04. Eltako FKS-B: Eltako, operating instructions
FKS-B, 30 000 478 - 1.
"""

from ...semantics.observable import Observable
from ...semantics.observers.scalar import scalar_factory
from ..id import EEP
from ..message import ValueWithContext
from ..profile import EEPDataField, EEPSpecification, EEPTelegram, Entity

_STATUS = 0

# DB1 when DB0.0 (FL) is set; the codes the specification does not name are reserved
_FAILURE_OF_CODE: dict[int, str] = {
    17: "measurement_error",
    18: "battery_empty",
    20: "frost_protection",
    33: "blocked_valve",
    36: "end_point_detection_error",
    40: "no_valve",
    49: "not_taught_in",
    53: "no_response_from_controller",
    54: "teach_in_error",
}
_BATTERY_EMPTY = 18

_STATUS_FIELDS = [
    # DB3: current valve position 0–100 %
    EEPDataField(
        id="CP",
        name="Current valve position",
        offset=0,
        size=8,
        range_min=0,
        range_max=100,
        scale_min_fn=lambda _: 0.0,
        scale_max_fn=lambda _: 100.0,
        unit_fn=lambda _: "%",
        observable=Observable.VALVE_POSITION,
    ),
    # DB2: feed temperature 20–80 °C (TS = 0) or temperature set point 10–30 °C (TS = 1)
    EEPDataField(
        id="FTS",
        name="Feed temperature or temperature set point",
        offset=8,
        size=8,
        range_min=0,
        range_max=255,
        scale_min_fn=lambda raw: 10.0 if raw.get("TS") else 20.0,
        scale_max_fn=lambda raw: 30.0 if raw.get("TS") else 80.0,
        unit_fn=lambda _: "°C",
    ),
    # DB1: room temperature 10–30 °C (FL = 0) or failure code (FL = 1), the code left unscaled
    EEPDataField(
        id="TMPFC",
        name="Room temperature or failure code",
        offset=16,
        size=8,
        range_min=0,
        range_max=255,
        scale_min_fn=lambda raw: 0.0 if raw.get("FL") else 10.0,
        scale_max_fn=lambda raw: 255.0 if raw.get("FL") else 30.0,
        unit_fn=lambda raw: "" if raw.get("FL") else "°C",
    ),
    EEPDataField(
        id="MST",
        name="Measurement status",
        offset=24,
        size=1,
        range_enum={0: "Active", 1: "Inactive"},
    ),
    EEPDataField(
        id="STR",
        name="Status request",
        offset=25,
        size=1,
        range_enum={0: "No change", 1: "Status requested"},
    ),
    EEPDataField(
        id="LRNB",
        name="LRN Bit",
        offset=28,
        size=1,
        range_enum={0: "Teach-in telegram", 1: "Data telegram"},
    ),
    EEPDataField(
        id="BLS",
        name="Button lock status",
        offset=29,
        size=1,
        range_enum={0: "Unlocked", 1: "Locked"},
        observable=Observable.BUTTON_LOCK,
        true_values=frozenset({1}),
    ),
    EEPDataField(
        id="TS",
        name="Temperature selection",
        offset=30,
        size=1,
        range_enum={0: "Feed temperature", 1: "Temperature set point"},
    ),
    EEPDataField(
        id="FL",
        name="Failure",
        offset=31,
        size=1,
        range_enum={0: "No failure", 1: "Failure"},
    ),
]


def _measured(raw: dict[str, int]) -> bool:
    """Whether the temperature measurements are on (MST = 0)."""
    return raw.get("MST") == 0


def _resolve_room_temperature(
    raw: dict[str, int], scaled: dict[str, ValueWithContext], _config: dict
) -> ValueWithContext | None:
    """Room temperature, unless a failure code takes its place or the measurement is off."""
    room = scaled.get("TMPFC")
    if room is None or raw.get("FL") != 0 or not _measured(raw):
        return None
    return ValueWithContext(value=room.value, unit="°C", name="Room temperature")


def _resolve_feed_temperature(
    raw: dict[str, int], scaled: dict[str, ValueWithContext], _config: dict
) -> ValueWithContext | None:
    """Feed temperature, if DB2 carries it and the measurement is on."""
    feed = scaled.get("FTS")
    if feed is None or raw.get("TS") != 0 or not _measured(raw):
        return None
    return ValueWithContext(value=feed.value, unit="°C", name="Feed temperature")


def _resolve_setpoint(
    raw: dict[str, int], scaled: dict[str, ValueWithContext], _config: dict
) -> ValueWithContext | None:
    """The set point the actuator reports, if DB2 carries it."""
    setpoint = scaled.get("FTS")
    if setpoint is None or raw.get("TS") != 1:
        return None
    return ValueWithContext(
        value=setpoint.value, unit="°C", name="Temperature set point"
    )


def _resolve_failure(
    raw: dict[str, int], _scaled: dict[str, ValueWithContext], _config: dict
) -> ValueWithContext | None:
    """The failure the actuator reports, "none" without one.

    A code the specification does not name is "other": the failure bit itself is defined, so a
    failure is known even when its kind is not.
    """
    if raw.get("FL") == 0:
        return ValueWithContext(value="none", name="Valve failure")
    if raw.get("FL") != 1:
        return None
    failure = _FAILURE_OF_CODE.get(raw.get("TMPFC", -1), "other")
    return ValueWithContext(value=failure, name="Valve failure")


def _resolve_battery_low(
    raw: dict[str, int], _scaled: dict[str, ValueWithContext], _config: dict
) -> ValueWithContext | None:
    """Battery low when the actuator reports "battery empty"; not low without a failure.

    Another failure takes the place of the code, so it tells nothing about the battery.
    """
    if raw.get("FL") == 0:
        return ValueWithContext(value=False, name="Battery low")
    if raw.get("FL") == 1 and raw.get("TMPFC") == _BATTERY_EMPTY:
        return ValueWithContext(value=True, name="Battery low")
    return None


EEP_A5_20_04 = EEPSpecification(
    eep=EEP("A5-20-04"),
    name="HVAC component – radiator valve actuator with feed and room temperature (BI-DIR)",
    telegrams={_STATUS: EEPTelegram(name="Status", datafields=_STATUS_FIELDS)},
    semantic_resolvers={
        Observable.TEMPERATURE: _resolve_room_temperature,
        Observable.FEED_TEMPERATURE: _resolve_feed_temperature,
        Observable.TEMPERATURE_SETPOINT: _resolve_setpoint,
        Observable.VALVE_FAILURE: _resolve_failure,
        Observable.BATTERY_LOW: _resolve_battery_low,
    },
    observers=[
        scalar_factory(Observable.VALVE_POSITION),
        scalar_factory(Observable.TEMPERATURE),
        scalar_factory(Observable.FEED_TEMPERATURE),
        scalar_factory(Observable.TEMPERATURE_SETPOINT),
        scalar_factory(Observable.VALVE_FAILURE),
        scalar_factory(Observable.BATTERY_LOW),
        scalar_factory(Observable.BUTTON_LOCK),
    ],
    entities=[
        Entity(id="valve_position", observables=frozenset({Observable.VALVE_POSITION})),
        Entity(id="temperature", observables=frozenset({Observable.TEMPERATURE})),
        Entity(
            id="feed_temperature", observables=frozenset({Observable.FEED_TEMPERATURE})
        ),
        Entity(
            id="temperature_setpoint",
            observables=frozenset({Observable.TEMPERATURE_SETPOINT}),
        ),
        Entity(id="valve_failure", observables=frozenset({Observable.VALVE_FAILURE})),
        Entity(id="battery_low", observables=frozenset({Observable.BATTERY_LOW})),
        Entity(id="button_lock", observables=frozenset({Observable.BUTTON_LOCK})),
    ],
    # it listens only briefly after each telegram it sends (the specification: a command within
    # 1100 ms with 4BS teach-in); no command is kept yet
    listens_only_after_sending=True,
    # the specification: the actuator learns the controller's ID at teach-in, so each valve gets
    # a sender of its own, which also keeps valves apart where a module sends unaddressed (ESP2)
    uses_addressed_sending=False,
)

__all__ = ["EEP_A5_20_04"]
