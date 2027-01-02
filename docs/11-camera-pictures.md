<!-- prose-check: mode=tech-informal -->
# Camera Pictures

The map's "Cameras" switch shows public cameras at rivers, sloughs, beaches, and low roads around the Bay Area. Sentinel can also save the pictures of the Caltrans ones, because Caltrans doesn't keep them. Saved pictures show which places flooded and which stayed dry, for checking a flood forecast.

## Map Layer

A video camera marks a place with live video, and a photo camera marks the others. The shade of a marker says how new the camera's picture is.

| Shade | Picture |
|---|---|
| bright | from the last 90 minutes |
| paler | from the last 24 hours |
| gray | older, or the camera is down |

A place with two cameras has the shade of the newer picture. The page asks the cameras again at 5-minute intervals while the switch is on.

A click opens the newest picture. Caltrans sends one about every 5 minutes, and USGS takes 15 to 60. Many USGS cameras stop at night. Four Caltrans cameras have live video, which starts by itself without sound. Caltrans's video server refuses some requests at random, so a video can take up to half a minute to start, and the picture stays up until then. If the browser doesn't let videos start by themselves, the popup says "press play for live video".

The pictures and videos go straight from the owners to the reader's browser, without the server.

## Saving

Saving is off by default. To turn it on, set this in the env file and recreate the backend:

```bash
SENTINEL_CAMERA_ARCHIVE_ENABLED=1
```

It needs the image archive (`SENTINEL_ARCHIVE_ENABLED`), a profile with cameras on its map, and outbound HTTPS to `cwwp2.dot.ca.gov` and `api.weather.gov`. The twelve cameras take about 145 MB a day.

The backend asks the cameras at 2-minute intervals and saves a new picture once. The "Temporarily Unavailable" card that Caltrans sends for a broken camera isn't saved. USGS keeps the pictures of its own cameras, and its [camera service](https://api.waterdata.usgs.gov/docs/nims/) gives them out by date, so Sentinel doesn't save those.

The files are in the image archive's folder, with all times in UTC:

```text
cameras/2027-01-02/day.json
cameras/2027-01-02/TV950/20270102T120009Z.jpg
```

## Retention

All pictures are kept for `SENTINEL_CAMERA_KEEP_DAYS` days, 90 by default. After that, only the days with a flood alert stay. An alert is any kind with "Flood" in its name from the National Weather Service's office for the area (San Francisco), which covers both storms and king tides.

The backend looks the alerts up at 10-minute intervals and notes them in the day's `day.json`, together with the hours in which it looked. A day is deleted only if all 24 hours are noted and there was no alert. A day on which Sentinel or the weather service was down for an hour is therefore kept, and so is a day whose record is missing or damaged. To keep a day by hand, delete its `day.json`.

Look-ups and deletes go by the weather service's clock. If the computer's clock is over 5 minutes off, the look-up fails and its hour stays open, which keeps the day. Nothing is deleted without a look-up in the last hour and a new picture from some camera in the last day.

## Status

`GET /api/cameras/saved` gives the state of each camera, the time of its last saved picture, and the flood alerts in effect.

| State | Meaning |
|---|---|
| `working` | its pictures are saved |
| `unavailable` | the camera is down, by Caltrans's own card |
| `no new pictures` | its newest picture is over a day old |
| `failed` | it couldn't be reached or its picture couldn't be saved, and the log says why |
| `not asked yet` | the backend has just started |

A failure is logged when it starts and when it ends. It opens no alarm.
