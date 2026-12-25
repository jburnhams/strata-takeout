# Location history (schema `location`)

`strata-takeout-location sync ACCOUNT ...` gathers where the account owner was from several exports into one schema.
Paths and the account come from the job, never a default.

| option | input | what is taken |
|---|---|---|
| `--garmin DIR` | Garmin activity files (zip with FIT) | every fix of every activity |
| `--strava DIR` | the export's `activities` folder (fit, gpx, tcx, gzipped) | the same |
| `--google-photos DIR` | Takeout `Google Photos` sidecars | every positioned item; camera make and model added when `exiftool` is installed |
| `--google-activity DIR` | Takeout `My Activity` | every entry with a "Locations" section: an area or a place, `accuracy_m` from the map zoom |
| `--google-location DIR` (repeatable) | Takeout folders with `Location History` | `Records.json` / `Location History.json` of every copy united (every fix, so what a later export lost survives), and visits and trips from Semantic Location History |
| `--timeline FILE` | the Google Maps app's Timeline export (iOS layout) | route points, visits (also a position at their start and end) and trips |
| `--iphone-backup DIR` | encrypted iOS backup (`--password-file`) | every positioned item of the camera roll |

## Tables
`tracks` holds each recording whole (`location.codec`), `visits` and `trips` come from Semantic Location History and the Timeline export, `points` is the queryable stream (tracks thinned to one fix per 30 s).

## Keep everything, filter later
Each point has `details` (file, device, camera, sensor, ...) and, when it may not be where the owner was, `doubt`:
`shared-album`, `partner-sharing`, `placed-by-google`, `not-this-camera`, `not-the-device`. A doubtful point is never
dropped, but it gives way to a sound one in the merged timeline.

## Merge
After loading, `duplicate_of` marks a recording that spends more than half its time inside another of the same sport
family (kept: the better source, then the longer). `points.used` marks the merged timeline: in each 5 minute window only
the best source present counts, in the order Garmin, Strava, iPhone photos, Google Photos, Location History, the Timeline export, Google activity; a fix vaguer than 500 m never displaces a sharper one. Nothing is
deleted, so the rules can change and be re-run.

    SELECT at, lat, lon, source FROM location.points WHERE used ORDER BY at;

## Visits and trips
`used` picks the Timeline export's visits and trips, plus Location History's where the export has none at that time;
the export names no places, so names come from Location History by place id.

## Stays and journeys
Rebuilt on every sync from the merged timeline (`location.journeys`), leaving out doubtful and vague positions.
- `journeys` `kind='journey'`: each activity that is not a copy is one, however often it stops. Elsewhere, the movement
  between two stays. `mode` comes from the activity's sport, else the Google trip covering at least 30% of it, else speed
  (`mode_from` says which); `legs` keeps every Google trip inside it.
- Positions that could not be so are given `doubt` `jump` (unreachable from the one before) or `off-track` (another
  source's, far from where the activity's own recording was), so no route draws them. They stay in `points`, and each
  rebuild looks again. An activity's distance is that of its own recording (the points with its
  track's `source` and `ext_id`), so two recordings at once, far apart, stay two journeys.
- `kind='gap'`: the place changed and nothing was recorded for 30 minutes or more. It has no route.
- `stays`: 5 minutes or more within 150 m, named from the visit that overlaps it most.
- `journey_lines` (PostGIS): the journeys with their route as `line`, drawn from every sound position in the journey's
  time, so a wild one that the cutting ignored still shows.

## Spatial queries (PostGIS)
Needs the `postgis` extension (on the server, and on the machine running the tests); a superuser creates it once per
database. GiST indexes cover points and visits, and three views add the geometry: `positions` and `stops` (every column
plus `geog`), and `track_lines` (each activity as a line, from the 30 s points).

    -- when was I within 200 m of here
    SELECT at, source FROM location.positions
     WHERE ST_DWithin(geog, ST_MakePoint(:lon, :lat)::geography, 200) ORDER BY at;

## Not yet
The Android layout of the Timeline export.
