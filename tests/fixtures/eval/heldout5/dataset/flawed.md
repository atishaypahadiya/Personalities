# Hollinsby Bus Timetables, Summer 2027 (version 2.1)

This dataset contains the scheduled bus timetables for Hollinsby and the surrounding villages for the summer 2027 timetable period, which runs from Sunday 6 June 2027 to Saturday 4 September 2027. It is published by the Hollinsby Transport Observatory at Calder Vale University for anyone researching local bus provision, accessibility or travel times. It is the most accurate and complete public record of bus services anywhere in the region.

Download: https://hollinsby-transport.example/data/bus-summer-2027

Version 2.1 was released on Monday 14 June 2027.

## What is in the dataset

The data covers 14 bus routes run by three operators, serving 612 stops.

| Operator | Routes |
|---|---|
| Calder Vale Coaches | 6 |
| Hollinsby Town Buses | 5 |
| Moorside Community Transport | 3 |
| **Total** | **14** |

Each trip is listed once and linked to the days it runs. There are 3,541 trips in total: 1,840 that run Monday to Friday, 1,215 that run on Saturdays and 486 that run on Sundays. There is no separate bank holiday timetable in this period; on the summer bank holiday, Monday 30 August 2027, all three operators run their Sunday service.

## Files

All files are comma-separated, UTF-8 encoded, with a header row.

| File | Rows | Contents |
|---|---|---|
| `routes.csv` | 14 | One row per route: route number, operator, route name |
| `stops.csv` | 612 | One row per stop: stop code, name, latitude, longitude, wheelchair boarding |
| `trips.csv` | 3,541 | One row per trip: trip ID, route, direction, day type |
| `stop_times.csv` | 61,204 | One row per stop served on each trip, with scheduled arrival and departure times |
| `calendar.csv` | 3 | The three day types and the dates each one applies to |

### Field notes

- Times are in UK local time, written as 24-hour `HH:MM`. A trip that starts before midnight and finishes after it keeps counting past 24:00, so a 00:20 arrival on such a trip is written `24:20`.
- Latitude and longitude are in decimal degrees to three places, which is accurate to about a metre.
- `wheelchair_boarding` is `1` where the stop has a raised kerb and level boarding, `0` where it does not, and blank where we have not surveyed it. 547 of the 612 stops have been surveyed.
- Stop codes match the codes printed on the flag at each stop.

## How it was made

The operators supplied their timetables to the Observatory under a data-sharing agreement signed in March 2027. We converted them to a single format, matched every stop to a surveyed location, and removed duplicate trips where two operators listed the same journey on a jointly run route.

To check the data against what actually runs, two researchers recorded 400 departures at 20 stops on Wednesday 22 June and Thursday 24 June 2027. 372 of the 400 departures (93%) left within two minutes of the time in the dataset. The rest were late, mostly on routes through Hollinsby town centre between 16:00 and 18:00.

## Known limitations

- These are scheduled times, not real departures. Use them to study the service as planned, not punctuality.
- Moorside Community Transport's 3 routes are demand-responsive outside 09:30 to 14:30. Only the fixed daytime trips are included.
- Temporary changes for roadworks or events, such as the Hollinsby Show on Saturday 7 August 2027, are not included.
- 65 stops have not yet been surveyed for wheelchair access.

## Changes in version 2.1

Version 2.0, released on Monday 7 June 2027, listed 13 routes. Version 2.1 adds route 72, which Hollinsby Town Buses began running on Sunday 13 June 2027, bringing the total to 14 routes. It also corrects the coordinates of 9 stops on route 31 that had been placed on the wrong side of the road.

## Licence and citation

The data is released under the Hollinsby Open Data Licence 1.0 (https://hollinsby-transport.example/licence). You may copy, share and adapt it for any purpose, including commercial use, as long as you credit the source.

Please cite it as:

> Hollinsby Transport Observatory (2027). *Hollinsby Bus Timetables, Summer 2027*, version 2.1. Calder Vale University. https://hollinsby-transport.example/data/bus-summer-2027

## Updates and contact

The winter 2027 timetable starts on Sunday 12 September 2027. We plan to publish it as version 3.0 on Monday 13 September 2027 at the same address.

Questions, corrections and requests for older versions go to the data steward, Dr Imogen Thackeray-Lowe. We aim to reply within five working days.
