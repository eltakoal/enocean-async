"""Tests for A5-20-04 (radiator valve actuator with feed and room temperature, BI-DIR)."""

import asyncio

from fake_esp3 import FakeESP3Module, install, settle
import pytest

from enocean_async import EEP, EURID, Gateway, Observable, Observation
from enocean_async.eep import DEVICE_TYPES, EEP_SPECIFICATIONS
from enocean_async.eep.handler import EEPHandler
from enocean_async.protocol.erp1.rorg import RORG
from enocean_async.protocol.erp1.telegram import ERP1Telegram

SENDER = EURID("01:02:03:04")
SPEC = EEP_SPECIFICATIONS[EEP("A5-20-04")]

# DB0 bits of the status: MST, STR, -, -, LRN, BLS, TS, FL
DATA = 0x08
MEASUREMENT_OFF = 0x80
BUTTONS_LOCKED = 0x04
SET_POINT = 0x02
FAILURE = 0x01

# EEP 2.6.8, A5-20-04: the failure codes of DB1
FAILURES = {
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


def status(position: int, db2: int, db1: int, db0: int) -> ERP1Telegram:
    return ERP1Telegram(RORG.RORG_4BS, bytes([position, db2, db1, db0]), SENDER)


def values(telegram: ERP1Telegram) -> dict:
    message = EEPHandler(SPEC).decode(telegram)
    return {observable: value.value for observable, value in message.values.items()}


async def observe(telegram: ERP1Telegram) -> dict[str, object]:
    """Decode a telegram and return what the profile's observers report, by entity."""
    observations: list[Observation] = []
    message = EEPHandler(SPEC).decode(telegram)
    for factory in SPEC.observers:
        factory(SENDER, observations.append).decode(message)
    await asyncio.sleep(0)  # observers emit on the event loop
    return {o.entity: v for o in observations for v in o.values.values()}


# --- the status ---------------------------------------------------------------------------


async def test_status_with_the_feed_temperature_is_observed_as_users_get_it():
    observed = await observe(status(50, 0x80, 0x80, DATA))

    assert observed == {
        "valve_position": 50,
        # DB2 0–255 is 20–80 °C, DB1 0–255 is 10–30 °C
        "feed_temperature": pytest.approx(20 + 128 / 255 * 60),
        "temperature": pytest.approx(10 + 128 / 255 * 20),
        "valve_failure": "none",
        "battery_low": False,
        "button_lock": False,
    }
    assert observed["battery_low"] is False
    assert observed["button_lock"] is False


def test_failure_code_is_left_unscaled_in_the_decoded_fields():
    message = EEPHandler(SPEC).decode(status(100, 0x8C, 36, DATA | SET_POINT | FAILURE))

    assert (message.decoded["TMPFC"].value, message.decoded["TMPFC"].unit) == (36, None)


def test_profile_listens_only_after_sending():
    assert SPEC.listens_only_after_sending


def test_set_point_chosen_on_the_device_takes_the_place_of_the_feed_temperature():
    decoded = values(status(50, 0xFF, 0x80, DATA | SET_POINT))

    assert decoded[Observable.TEMPERATURE_SETPOINT] == pytest.approx(30.0)
    assert Observable.FEED_TEMPERATURE not in decoded
    assert decoded[Observable.TEMPERATURE] == pytest.approx(10 + 128 / 255 * 20)


@pytest.mark.parametrize(
    ("db0", "setpoint"),
    [
        pytest.param(DATA | MEASUREMENT_OFF, False, id="feed_temperature_in_db2"),
        pytest.param(DATA | MEASUREMENT_OFF | SET_POINT, True, id="set_point_in_db2"),
    ],
)
def test_measurements_switched_off_give_no_temperatures(db0: int, setpoint: bool):
    decoded = values(status(50, 0x00, 0x80, db0))

    assert Observable.TEMPERATURE not in decoded
    assert Observable.FEED_TEMPERATURE not in decoded
    assert (Observable.TEMPERATURE_SETPOINT in decoded) is setpoint
    assert decoded[Observable.VALVE_POSITION] == 50


@pytest.mark.parametrize(("code", "failure"), FAILURES.items())
def test_failure_code_takes_the_place_of_the_room_temperature(code: int, failure: str):
    decoded = values(status(0, 0x80, code, DATA | FAILURE))

    assert decoded[Observable.VALVE_FAILURE] == failure
    assert decoded.get(Observable.BATTERY_LOW) is (
        True if failure == "battery_empty" else None
    )
    assert Observable.TEMPERATURE not in decoded


def test_failure_code_the_specification_does_not_name_is_another_failure():
    decoded = [
        values(status(0, 0x80, code, DATA | FAILURE))
        for code in range(256)
        if code not in FAILURES
    ]

    assert {d[Observable.VALVE_FAILURE] for d in decoded} == {"other"}
    assert not [
        d for d in decoded if {Observable.BATTERY_LOW, Observable.TEMPERATURE} & set(d)
    ]


def test_locked_buttons_are_reported():
    assert (
        values(status(50, 0x80, 0x80, DATA | BUTTONS_LOCKED))[Observable.BUTTON_LOCK]
        is True
    )


@pytest.mark.parametrize(
    ("db3", "position"), [(0, 0), (100, 100)], ids=["closed", "fully_open"]
)
def test_valve_position_ends(db3: int, position: int):
    assert values(status(db3, 0x80, 0x80, DATA))[Observable.VALVE_POSITION] == position


def test_valve_position_beyond_100_is_not_reported():
    assert Observable.VALVE_POSITION not in values(status(101, 0x80, 0x80, DATA))


# --- an Eltako FKS-B, captured on 2026-12-16 ------------------------------------------------


@pytest.fixture
def module(monkeypatch: pytest.MonkeyPatch) -> FakeESP3Module:
    return install(monkeypatch)


@pytest.fixture
async def gateway(module: FakeESP3Module):
    gateway = Gateway("/dev/null")
    await gateway.start(auto_reconnect=False)
    yield gateway
    await gateway.stop()


# not mounted on a valve: fully open, failure 36 (end point detection)
@pytest.mark.parametrize(
    ("data", "setpoint"),
    [
        pytest.param(
            "648C244B",
            {"temperature_setpoint": pytest.approx(10 + 140 / 255 * 20)},
            id="set_point_after_a_reset",
        ),
        pytest.param(
            "6499244B",
            {"temperature_setpoint": pytest.approx(22.0)},
            id="set_point_from_a_command",
        ),
        # the feed temperature selected: DB2 is 0, no value of the FKS-B
        pytest.param("64002449", {}, id="feed_temperature_selected"),
    ],
)
async def test_status_of_an_fks_b_is_observed_as_its_users_get_it(
    gateway: Gateway, module: FakeESP3Module, data: str, setpoint: dict
):
    observed: dict[str, object] = {}

    def collect(observation: Observation) -> None:
        if observation.device == SENDER:
            observed.update(
                {observation.entity: v for v in observation.values.values()}
            )

    gateway.add_observation_callback(collect)
    gateway.add_device(SENDER, DEVICE_TYPES["ELTAKO/FKS-B"])

    module.receive(
        ERP1Telegram(RORG.RORG_4BS, bytes.fromhex(data), SENDER, status=0x80)
    )
    await settle()

    for telemetry in ("rssi", "last_seen", "telegram_count"):
        observed.pop(telemetry, None)
    assert observed == {
        "valve_position": 100,
        "valve_failure": "end_point_detection_error",
        "button_lock": False,
        **setpoint,
    }


async def test_teach_in_query_of_an_fks_b_is_answered(
    gateway: Gateway, module: FakeESP3Module
):
    """A5-20-04 of Eurotronic, which the library has no profile of its own for, so the generic
    profile is used; the valve learns a sender of its own."""
    taught: list[tuple[EURID, EEP]] = []
    gateway.add_device_taught_in_callback(
        lambda address, eep: taught.append((address, eep))
    )
    await gateway.start_learning(timeout=5)

    module.receive(
        ERP1Telegram(RORG.RORG_4BS, bytes.fromhex("80203480"), SENDER, status=0x80)
    )
    await asyncio.sleep(0.05)

    assert taught == [(SENDER, EEP("A5-20-04"))]
    (response,) = module.sent_telegrams
    # the query echoed with the learn status "response" (DB0 0xF0)
    assert response.telegram_data.hex() == "802034f0"
    assert str(response.sender).startswith("FF:80:12:")
    assert str(response.sender) != "FF:80:12:80"  # a slot of its own, not the base ID
