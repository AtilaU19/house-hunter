"""Single-vehicle transit access from a GTFS feed. Every feed here is synthetic.

The invented city has stops on one meridian, LAT0 + k * STEP, so the distance
between stops k and k + 3 is three steps and the interpolated times are exact.
"""

from __future__ import annotations

import csv
import io
import zipfile
from datetime import date, timedelta
from pathlib import Path

import pytest

from househunter import transit
from househunter.transit import TransitError

LAT0, LON0 = -10.0, -40.0
STEP = 0.001  # degrees of latitude, about 111.2 m
TUE = date(2030, 1, 8)
WED = date(2030, 1, 9)
THU = date(2030, 1, 10)
assert (TUE.weekday(), WED.weekday(), THU.weekday()) == (1, 2, 3)

WEEK_CALENDAR = [
    {
        "service_id": "WK",
        "monday": "1",
        "tuesday": "1",
        "wednesday": "1",
        "thursday": "1",
        "friday": "1",
        "saturday": "0",
        "sunday": "0",
        "start_date": "20290101",
        "end_date": "20301231",
    }
]


def meridian(count: int = 5, step: float = STEP) -> list[dict]:
    return [
        {
            "stop_id": f"S{k}",
            "stop_name": f"Stop {k}",
            "stop_lat": LAT0 + k * step,
            "stop_lon": LON0,
        }
        for k in range(count)
    ]


def trip_block(
    route: str, trip_id: str, stop_ids: list[str], times: list[tuple[str, str]], service="WK"
) -> tuple[dict, list[dict]]:
    """One trip row and its stop_times rows. times: (arrival, departure) per stop, "" if blank."""
    trip = {"route_id": route, "service_id": service, "trip_id": trip_id}
    rows = [
        {
            "trip_id": trip_id,
            "stop_id": stop_id,
            "stop_sequence": seq,
            "arrival_time": arr,
            "departure_time": dep,
        }
        for seq, (stop_id, (arr, dep)) in enumerate(zip(stop_ids, times, strict=True), start=1)
    ]
    return trip, rows


def straight_times(hours_minutes: list[str]) -> list[tuple[str, str]]:
    """Stated arrival and departure equal, one per stop."""
    return [(t, t) for t in hours_minutes]


def make_zip(
    tmp_path: Path,
    tables: dict[str, list[dict]],
    *,
    folder: str = "",
    bom: bool = False,
    name: str = "feed.zip",
) -> Path:
    path = tmp_path / name
    with zipfile.ZipFile(path, "w") as zf:
        for table, rows in tables.items():
            fields: list[str] = []
            for row in rows:
                fields += [key for key in row if key not in fields]
            buffer = io.StringIO()
            writer = csv.DictWriter(buffer, fieldnames=fields, lineterminator="\n")
            writer.writeheader()
            writer.writerows(rows)
            text = buffer.getvalue()
            if bom:
                text = "\ufeff" + text
            member = f"{folder}/{table}" if folder else table
            zf.writestr(member, text.encode("utf-8"))
    return path


def feed_tables(
    *,
    stops: list[dict] | None = None,
    routes: list[dict] | None = None,
    trips: list[dict],
    stop_times: list[dict],
    calendar: list[dict] | None = WEEK_CALENDAR,
    calendar_dates: list[dict] | None = None,
    frequencies: list[dict] | None = None,
) -> dict[str, list[dict]]:
    if routes is None:
        route_ids = list(dict.fromkeys(t["route_id"] for t in trips))
        routes = [{"route_id": r, "route_short_name": r} for r in route_ids]
    tables: dict[str, list[dict]] = {
        "stops.txt": stops if stops is not None else meridian(),
        "routes.txt": routes,
        "trips.txt": trips,
        "stop_times.txt": stop_times,
    }
    if calendar is not None:
        tables["calendar.txt"] = calendar
    if calendar_dates is not None:
        tables["calendar_dates.txt"] = calendar_dates
    if frequencies is not None:
        tables["frequencies.txt"] = frequencies
    return tables


def build(tmp_path: Path, trip_blocks: list[tuple[dict, list[dict]]], **kwargs) -> Path:
    trips = [t for t, _ in trip_blocks]
    stop_times = [row for _, rows in trip_blocks for row in rows]
    folder = kwargs.pop("folder", "")
    bom = kwargs.pop("bom", False)
    name = kwargs.pop("name", "feed.zip")
    tables = feed_tables(trips=trips, stop_times=stop_times, **kwargs)
    return make_zip(tmp_path, tables, folder=folder, bom=bom, name=name)


def line_1(times=None, trip_id="T1", route="R1") -> tuple[dict, list[dict]]:
    """Stops S0..S4 at 08:00, 08:05, 08:10, 08:15, 08:20 (20 minutes from S0 to S4)."""
    if times is None:
        times = straight_times(["08:00:00", "08:05:00", "08:10:00", "08:15:00", "08:20:00"])
    return trip_block(route, trip_id, ["S0", "S1", "S2", "S3", "S4"], times)


def point_on_stop(k: int) -> tuple[float, float]:
    return LAT0 + k * STEP, LON0


def near_home(stop: int = 0) -> tuple[float, float]:
    return point_on_stop(stop)


def load(path: Path, day: date | None = TUE) -> transit.Feed:
    return transit.Feed.load(path, day)


def test_direct_line_found_with_hand_computed_minutes(tmp_path):
    path = build(tmp_path, [line_1()])
    feed = load(path)
    home = near_home(0)
    place = point_on_stop(4)
    access = feed.to_place(*place, 50)
    # Ride 08:00 -> 08:20 is 20 min. One departure, so the wait is 480 / 1 = 480, capped at 20.
    # Walks are zero (both points on the stops). Total 0 + 20 + 20 + 0 = 40.
    assert access.options(*home, 50) == [
        transit.Option(
            route="R1",
            stop="Stop 0",
            walk_m=0,
            walk_end_m=0,
            ride_min=20,
            wait_min=20,
            total_min=40,
            departures=1,
        )
    ]


def test_wrong_direction_is_refused(tmp_path):
    feed = load(build(tmp_path, [line_1()]))
    access = feed.to_place(*point_on_stop(0), 50)
    assert access.options(*point_on_stop(4), 50) == []


def test_transfer_only_is_refused(tmp_path):
    first = trip_block(
        "A", "TA", ["S0", "S1", "S2"], straight_times(["08:00:00", "08:05:00", "08:10:00"])
    )
    second = trip_block(
        "B", "TB", ["S2", "S3", "S4"], straight_times(["08:12:00", "08:16:00", "08:20:00"])
    )
    feed = load(build(tmp_path, [first, second]))
    access = feed.to_place(*point_on_stop(4), 50)
    assert access.options(*point_on_stop(0), 50) == []
    # Each leg alone is fine: S2 to S4 by line B.
    assert [o.route for o in access.options(*point_on_stop(2), 50)] == ["B"]


def test_loop_boards_before_alighting_and_takes_the_best_position(tmp_path):
    # The loop S0 -> S1 -> S0 -> S2 visits S0 twice. From S0 the best boarding is the
    # second visit: 08:08 -> 08:12 is 4 min, while the first visit would take 12 min.
    loop = trip_block(
        "L",
        "TL",
        ["S0", "S1", "S0", "S2"],
        straight_times(["08:00:00", "08:04:00", "08:08:00", "08:12:00"]),
    )
    feed = load(build(tmp_path, [loop]))
    access = feed.to_place(*point_on_stop(2), 50)
    assert access.options(*point_on_stop(0), 50) == [
        transit.Option(
            route="L",
            stop="Stop 0",
            walk_m=0,
            walk_end_m=0,
            ride_min=4,
            wait_min=20,
            total_min=24,
            departures=1,
        )
    ]
    # Boarding at S2 (the last stop of the loop) leaves nothing to reach.
    assert feed.to_place(*point_on_stop(1), 50).options(*point_on_stop(2), 50) == []


def test_blank_times_are_interpolated_by_distance(tmp_path):
    # Stops S0..S4 at 0, 1, 2, 3, 4 steps. Stated: S0 dep 08:00, S3 08:12, S4 arr 08:20.
    # Blank S1 and S2 sit between S0 and S3, at 1/3 and 2/3 of the distance:
    #   S1 = 08:00 + 12 min / 3 = 08:04 (29040 s), S2 = 08:00 + 12 min * 2 / 3 = 08:08 (29280 s).
    # Ride S1 -> S2 = 240 s = 4 min. Ride S0 -> S4 = 08:20 - 08:00 = 20 min.
    times = [("", "08:00:00"), ("", ""), ("", ""), ("08:12:00", "08:12:00"), ("08:20:00", "")]
    feed = load(build(tmp_path, [trip_block("R1", "T1", ["S0", "S1", "S2", "S3", "S4"], times)]))
    assert [
        o.ride_min for o in feed.to_place(*point_on_stop(2), 50).options(*point_on_stop(1), 50)
    ] == [4]
    assert [
        o.ride_min for o in feed.to_place(*point_on_stop(4), 50).options(*point_on_stop(0), 50)
    ] == [20]


def test_no_stated_times_uses_the_distance_estimate(tmp_path):
    # Stops two steps of 0.02 degrees apart (2 * 2223.9 m). No times at all.
    # Ride = 4447.8 m * 1.2 / (17 km/h = 283.33 m/min) = 18.84 min, rounded to 19.
    stops = meridian(3, step=0.02)
    blank = [("", "")] * 3
    trip = trip_block("R1", "T1", ["S0", "S1", "S2"], blank)
    feed = load(build(tmp_path, [trip], stops=stops))
    options = feed.to_place(LAT0 + 0.04, LON0, 50).options(LAT0, LON0, 50)
    assert options == [
        transit.Option(
            route="R1",
            stop="Stop 0",
            walk_m=0,
            walk_end_m=0,
            ride_min=19,
            wait_min=20,
            total_min=39,
            departures=1,
        )
    ]


def test_times_past_midnight_are_read_as_hours_over_24(tmp_path):
    times = straight_times(["24:50:00", "24:55:00", "25:00:00", "25:05:00", "25:10:00"])
    feed = load(build(tmp_path, [line_1(times)]))
    options = feed.to_place(*point_on_stop(4), 50).options(*point_on_stop(0), 50)
    assert [(o.ride_min, o.total_min) for o in options] == [(20, 40)]


def test_calendar_dates_only_feed_picks_the_day_with_most_trips(tmp_path):
    # Next Tuesday after today (so it is inside the 60-day look-ahead) and the Wednesday after.
    today = date.today()
    tuesday = today + timedelta(days=(1 - today.weekday()) % 7 or 7)
    wednesday = tuesday + timedelta(days=1)
    dates = [
        {"service_id": "A", "date": tuesday.strftime("%Y%m%d"), "exception_type": "1"},
        {"service_id": "B", "date": wednesday.strftime("%Y%m%d"), "exception_type": "1"},
    ]
    # Service A has two trips on Tuesday; service B has one trip on Wednesday.
    a1, a1_rows = line_1(trip_id="A1")
    a2, a2_rows = line_1(trip_id="A2")
    a1["service_id"] = a2["service_id"] = "A"
    b, b_rows = trip_block("R9", "B1", ["S0", "S1"], straight_times(["09:00:00", "09:05:00"]), "B")
    path = build(
        tmp_path,
        [(a1, a1_rows), (a2, a2_rows), (b, b_rows)],
        calendar=None,
        calendar_dates=dates,
    )
    feed = transit.Feed.load(path)
    assert feed.reference_day == tuesday
    options = feed.to_place(*point_on_stop(4), 50).options(*point_on_stop(0), 50)
    assert [(o.route, o.departures) for o in options] == [("R1", 2)]


def test_exception_removes_service_on_that_day(tmp_path):
    removed = [{"service_id": "WK", "date": "20300108", "exception_type": "2"}]
    path = build(tmp_path, [line_1()], calendar_dates=removed)
    with pytest.raises(TransitError, match="no trip runs on 2030-01-08"):
        transit.Feed.load(path, TUE)
    feed = transit.Feed.load(path, WED)
    assert feed.to_place(*point_on_stop(4), 50).options(*point_on_stop(0), 50)[0].route == "R1"


def test_reference_day_is_the_busiest_tuesday_to_thursday_then_the_earliest(tmp_path):
    today = date.today()
    first_tue = today + timedelta(days=(1 - today.weekday()) % 7)
    first_wed = today + timedelta(days=(2 - today.weekday()) % 7)
    calendar = [
        {
            **WEEK_CALENDAR[0],
            "service_id": "T",
            "monday": "0",
            "tuesday": "1",
            "wednesday": "0",
            "thursday": "0",
            "friday": "0",
            "start_date": (today - timedelta(days=30)).strftime("%Y%m%d"),
            "end_date": (today + timedelta(days=90)).strftime("%Y%m%d"),
        },
        {
            **WEEK_CALENDAR[0],
            "service_id": "W",
            "monday": "0",
            "tuesday": "0",
            "wednesday": "1",
            "thursday": "0",
            "friday": "0",
            "start_date": (today - timedelta(days=30)).strftime("%Y%m%d"),
            "end_date": (today + timedelta(days=90)).strftime("%Y%m%d"),
        },
    ]
    # Three Wednesday trips against two Tuesday trips: Wednesday wins.
    trips = [
        trip_block("R1", "T1", ["S0", "S1"], straight_times(["08:00:00", "08:05:00"]), "T"),
        trip_block("R1", "T2", ["S0", "S1"], straight_times(["08:30:00", "08:35:00"]), "T"),
        trip_block("R2", "W1", ["S0", "S1"], straight_times(["08:00:00", "08:05:00"]), "W"),
        trip_block("R2", "W2", ["S0", "S1"], straight_times(["08:30:00", "08:35:00"]), "W"),
        trip_block("R2", "W3", ["S0", "S1"], straight_times(["09:00:00", "09:05:00"]), "W"),
    ]
    path = build(tmp_path, trips, calendar=calendar)
    assert transit.Feed.load(path).reference_day == first_wed

    # Equal counts: the earliest of the candidate days wins.
    tie = [t for t in trips if t[0]["service_id"] == "T"] + [
        trip_block("R2", "W1", ["S0", "S1"], straight_times(["08:00:00", "08:05:00"]), "W"),
        trip_block("R2", "W2", ["S0", "S1"], straight_times(["08:30:00", "08:35:00"]), "W"),
    ]
    tie_path = build(tmp_path, tie, calendar=calendar, name="tie.zip")
    assert transit.Feed.load(tie_path).reference_day == min(first_tue, first_wed)


def test_feed_that_ended_in_the_past_uses_its_last_days(tmp_path):
    calendar = [{**WEEK_CALENDAR[0], "start_date": "20000101", "end_date": "20001231"}]
    path = build(tmp_path, [line_1()], calendar=calendar)
    reference = transit.Feed.load(path).reference_day
    # The last 60 days of the feed start 2000-11-01; the first Tue-Thu from there is chosen.
    expected = next(
        d
        for d in (date(2000, 11, 1) + timedelta(days=n) for n in range(60))
        if d.weekday() in (1, 2, 3)
    )
    assert reference == expected


def test_no_tuesday_to_thursday_service_is_an_error(tmp_path):
    monday_friday = [{**WEEK_CALENDAR[0], "tuesday": "0", "wednesday": "0", "thursday": "0"}]
    path = build(tmp_path, [line_1()], calendar=monday_friday)
    with pytest.raises(TransitError, match="Tuesday, Wednesday or Thursday"):
        transit.Feed.load(path)


def test_frequencies_multiply_departures_and_set_the_wait(tmp_path):
    # 06:00 to 10:00 every 300 s: 4 h * 3600 / 300 = 48 departures; wait 480 / 48 = 10.
    frequencies = [
        {"trip_id": "T1", "start_time": "06:00:00", "end_time": "10:00:00", "headway_secs": "300"}
    ]
    path = build(tmp_path, [line_1()], frequencies=frequencies)
    options = load(path).to_place(*point_on_stop(4), 50).options(*point_on_stop(0), 50)
    assert options == [
        transit.Option(
            route="R1",
            stop="Stop 0",
            walk_m=0,
            walk_end_m=0,
            ride_min=20,
            wait_min=10,
            total_min=30,
            departures=48,
        )
    ]


def test_very_frequent_service_waits_at_least_one_minute(tmp_path):
    # 06:00 to 22:00 every 60 s: 960 departures, so half the headway rounds to 0, raised to 1.
    frequencies = [
        {"trip_id": "T1", "start_time": "06:00:00", "end_time": "22:00:00", "headway_secs": "60"}
    ]
    path = build(tmp_path, [line_1()], frequencies=frequencies)
    option = load(path).to_place(*point_on_stop(4), 50).options(*point_on_stop(0), 50)[0]
    assert (option.wait_min, option.departures, option.total_min) == (1, 960, 21)


def test_bom_folder_column_order_and_extra_columns(tmp_path):
    stops = [
        {
            "stop_lon": LON0,
            "extra": "x",
            "stop_lat": LAT0 + k * STEP,
            "stop_name": f"Stop {k}",
            "stop_id": f"S{k}",
        }
        for k in range(5)
    ]
    trip, rows = line_1()
    rows = [
        {
            "departure_time": r["departure_time"],
            "shape_dist_traveled": "",
            "stop_sequence": r["stop_sequence"],
            "stop_id": r["stop_id"],
            "trip_id": r["trip_id"],
            "arrival_time": r["arrival_time"],
        }
        for r in rows
    ]
    path = build(tmp_path, [(trip, rows)], stops=stops, folder="city-gtfs", bom=True)
    options = load(path).to_place(*point_on_stop(4), 50).options(*point_on_stop(0), 50)
    assert [(o.route, o.ride_min, o.total_min) for o in options] == [("R1", 20, 40)]


def test_walk_limit_at_the_home_end_is_inclusive(tmp_path):
    feed = load(build(tmp_path, [line_1()]))
    access = feed.to_place(*point_on_stop(4), 50)
    home = (LAT0, LON0 + 0.001)  # about 109 m east of S0
    walk = transit.haversine_m(*home, *point_on_stop(0)) * transit.WALK_DETOUR_FACTOR
    exact = access.options(*home, walk)
    assert [(o.walk_m, o.total_min) for o in exact] == [(round(walk), round(walk / 80 + 40))]
    assert access.options(*home, walk - 0.01) == []


def test_walk_limit_at_the_place_end_is_inclusive(tmp_path):
    feed = load(build(tmp_path, [line_1()]))
    place = (LAT0 + 4 * STEP, LON0 + 0.001)  # about 109 m east of S4
    walk = transit.haversine_m(*place, *point_on_stop(4)) * transit.WALK_DETOUR_FACTOR
    exact = feed.to_place(*place, walk).options(*point_on_stop(0), 50)
    assert [o.walk_end_m for o in exact] == [round(walk)]
    assert feed.to_place(*place, walk - 0.01).options(*point_on_stop(0), 50) == []


def test_departures_add_up_over_patterns_and_the_best_ride_wins(tmp_path):
    # Route R2 has a full pattern (20 min S0 -> S4, one trip) and a direct pattern
    # (15 min S0 -> S4, two trips). Departures 1 + 2 = 3; the best ride is 15 min.
    full = trip_block(
        "R2",
        "F1",
        ["S0", "S1", "S2", "S3", "S4"],
        straight_times(["08:00:00", "08:05:00", "08:10:00", "08:15:00", "08:20:00"]),
    )
    direct_a = trip_block("R2", "D1", ["S0", "S4"], straight_times(["08:00:00", "08:15:00"]))
    direct_b = trip_block("R2", "D2", ["S0", "S4"], straight_times(["08:30:00", "08:45:00"]))
    feed = load(build(tmp_path, [full, direct_a, direct_b]))
    options = feed.to_place(*point_on_stop(4), 50).options(*point_on_stop(0), 50)
    assert options == [
        transit.Option(
            route="R2",
            stop="Stop 0",
            walk_m=0,
            walk_end_m=0,
            ride_min=15,
            wait_min=20,
            total_min=35,
            departures=3,
        )
    ]


def test_one_option_per_route_best_first_and_limit(tmp_path):
    slow = line_1(trip_id="S1", route="SLOW")
    fast = trip_block("FAST", "F1", ["S0", "S4"], straight_times(["08:00:00", "08:15:00"]))
    feed = load(build(tmp_path, [slow, fast]))
    access = feed.to_place(*point_on_stop(4), 50)
    assert [o.route for o in access.options(*point_on_stop(0), 50)] == ["FAST", "SLOW"]
    assert [o.route for o in access.options(*point_on_stop(0), 50, limit=1)] == ["FAST"]


def test_route_name_falls_back_to_long_name_then_id(tmp_path):
    routes = [
        {"route_id": "X1", "route_short_name": "", "route_long_name": "Long one"},
        {"route_id": "X2", "route_short_name": "", "route_long_name": ""},
    ]
    a = trip_block("X1", "A", ["S0", "S4"], straight_times(["08:00:00", "08:15:00"]))
    b = trip_block("X2", "B", ["S0", "S4"], straight_times(["08:00:00", "08:20:00"]))
    path = build(tmp_path, [a, b], routes=routes)
    options = load(path).to_place(*point_on_stop(4), 50).options(*point_on_stop(0), 50)
    assert [o.route for o in options] == ["Long one", "X2"]


def test_blank_and_zero_coordinates_are_skipped(tmp_path):
    stops = meridian() + [
        {"stop_id": "SB", "stop_name": "Blank", "stop_lat": "", "stop_lon": LON0},
        {"stop_id": "SZ", "stop_name": "Zero", "stop_lat": "0", "stop_lon": "0"},
    ]
    trip = trip_block(
        "R1",
        "T1",
        ["S0", "SB", "SZ", "S4"],
        straight_times(["08:00:00", "08:05:00", "08:10:00", "08:20:00"]),
    )
    feed = load(build(tmp_path, [trip], stops=stops))
    options = feed.to_place(*point_on_stop(4), 50).options(*point_on_stop(0), 50)
    assert [(o.stop, o.ride_min) for o in options] == [("Stop 0", 20)]


def test_no_stop_near_home_or_place_gives_no_line(tmp_path):
    feed = load(build(tmp_path, [line_1()]))
    far_home = (LAT0 + 0.5, LON0)
    assert feed.to_place(*point_on_stop(4), 800).options(*far_home, 800) == []
    far_place = (LAT0 - 0.5, LON0)
    assert feed.to_place(*far_place, 800).options(*point_on_stop(0), 800) == []


@pytest.mark.parametrize(
    "omit, message",
    [
        ("stops.txt", "stops.txt"),
        ("routes.txt", "routes.txt"),
        ("trips.txt", "trips.txt"),
        ("stop_times.txt", "stop_times.txt"),
    ],
)
def test_missing_required_file_is_a_transit_error(tmp_path, omit, message):
    tables = feed_tables(trips=[line_1()[0]], stop_times=line_1()[1])
    del tables[omit]
    path = make_zip(tmp_path, tables)
    with pytest.raises(TransitError, match=message.replace(".", r"\.")):
        load(path)


def test_neither_calendar_file_is_a_transit_error(tmp_path):
    path = build(tmp_path, [line_1()], calendar=None)
    with pytest.raises(TransitError, match="calendar"):
        load(path)


def test_missing_required_column_is_a_transit_error(tmp_path):
    stops = [{k: v for k, v in row.items() if k != "stop_lon"} for row in meridian()]
    path = build(tmp_path, [line_1()], stops=stops)
    with pytest.raises(TransitError, match="stop_lon"):
        load(path)


def test_file_that_is_not_a_zip_is_a_transit_error(tmp_path):
    path = tmp_path / "not-a-zip.zip"
    path.write_text("stop_id,stop_lat\nS0,1\n", encoding="utf-8")
    with pytest.raises(TransitError, match="not a readable zip"):
        load(path)


def test_bad_calendar_date_is_a_transit_error(tmp_path):
    calendar = [{**WEEK_CALENDAR[0], "start_date": "2030-01-01"}]
    path = build(tmp_path, [line_1()], calendar=calendar)
    with pytest.raises(TransitError, match="YYYYMMDD"):
        load(path)


def test_stop_sequence_that_is_not_a_number_is_a_transit_error(tmp_path):
    trip, rows = line_1()
    rows[1]["stop_sequence"] = "two"
    path = build(tmp_path, [(trip, rows)])
    with pytest.raises(TransitError, match="stop_sequence"):
        load(path)


def test_day_without_trips_is_a_transit_error(tmp_path):
    path = build(tmp_path, [line_1()])
    with pytest.raises(TransitError, match="no trip runs"):
        transit.Feed.load(path, date(2031, 6, 1))


def test_point_outside_the_earth_is_rejected(tmp_path):
    access = load(build(tmp_path, [line_1()])).to_place(*point_on_stop(4), 50)
    with pytest.raises(TransitError, match="not a valid point"):
        access.options(120.0, 0.0, 50)


def _ride_with(tmp_path, *trips: list[tuple[str, str]]) -> int:
    """Minutes riding from stop 0 to stop 4 when the route has these trips."""
    stops = [f"S{k}" for k in range(5)]
    blocks = [trip_block("R1", f"T{n}", stops, times) for n, times in enumerate(trips)]
    access = load(build(tmp_path, blocks)).to_place(*point_on_stop(4), 50)
    (option,) = access.options(*point_on_stop(0), 50)
    return option.ride_min


BLANK = ("", "")


def _ends(start: str, end: str) -> list[tuple[str, str]]:
    return [(start, start), BLANK, BLANK, BLANK, (end, end)]


def test_a_trip_that_ends_when_it_starts_does_not_give_the_ride(tmp_path):
    # Real feeds print the same time at both ends of some trips.
    instant = _ends("08:00:00", "08:00:00")
    assert _ride_with(tmp_path, instant, _ends("09:00:00", "09:12:00")) == 12


def test_the_trip_of_median_duration_represents_the_pattern(tmp_path):
    trips = [_ends("08:00:00", f"08:{m:02d}:00") for m in (30, 6, 10)]
    assert _ride_with(tmp_path, *trips) == 10


def test_only_impossible_times_fall_back_to_the_distance(tmp_path):
    # 4 steps of 111.2 m = 444.8 m: 1.2 * 444.8 / (17 km/h) = 1.88 -> 2 minutes.
    # In 20 seconds it would take 80 km/h.
    impossible = _ends("08:00:00", "08:00:20")
    assert _ride_with(tmp_path, _ends("08:00:00", "08:00:00"), impossible) == 2


# --- the order of the rows never decides --------------------------------------------


def test_trips_of_equal_duration_give_the_same_ride_in_any_order(tmp_path):
    stops = ["S0", "S1", "S2", "S3", "S4"]
    x = trip_block(
        "R1",
        "X",
        stops,
        straight_times(["08:00:00", "08:02:00", "08:05:00", "08:08:00", "08:10:00"]),
    )
    y = trip_block(
        "R1",
        "Y",
        stops,
        straight_times(["08:00:00", "08:05:00", "08:06:00", "08:07:00", "08:10:00"]),
    )
    rides = []
    for name, trips in (("xy.zip", [x, y]), ("yx.zip", [y, x])):
        access = load(build(tmp_path, trips, name=name)).to_place(*point_on_stop(3), 50)
        rides.append(access.options(*near_home(0), 50)[0].ride_min)
    assert rides[0] == rides[1]


def test_two_stops_at_one_point_give_the_same_name_in_any_order(tmp_path):
    names = []
    for turned in (False, True):
        stops = meridian()
        stops.append({**stops[0], "stop_id": "SX", "stop_name": "Alpha"})
        if turned:
            stops.reverse()
        other = trip_block(
            "R1",
            "T2",
            ["SX", "S1", "S2", "S3", "S4"],
            straight_times(["08:00:00", "08:05:00", "08:10:00", "08:15:00", "08:20:00"]),
        )
        path = build(tmp_path, [line_1(), other], stops=stops, name=f"{turned}.zip")
        access = load(path).to_place(*point_on_stop(4), 50)
        names.append(access.options(*near_home(0), 50)[0].stop)
    assert names == ["Alpha", "Alpha"]


def test_times_that_go_back_are_not_used(tmp_path):
    times = straight_times(["08:00:00", "08:10:00", "08:05:00", "08:20:00", "08:25:00"])
    access = load(build(tmp_path, [line_1(times)])).to_place(*point_on_stop(4), 50)
    # Estimated from the distance: 444.8 m * 1.2 at 17 km/h is 1.9 minutes, not the stated 25.
    assert access.options(*near_home(0), 50)[0].ride_min == 2
