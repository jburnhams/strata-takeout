# Location history (schema `location`)

`strata-takeout-location sync ACCOUNT ...` gathers where the account owner was from several exports into one schema.
Paths and the account come from the job, never a default.

| option | input | what is taken |
|---|---|---|
| `--garmin DIR` | Garmin activity files (zip with FIT) | every fix of every activity |
| `--strava DIR` | the export's `activities` folder (fit, gpx, tcx, gzipped) | the same |
| `--google-photos DIR` | Takeout `Google Photos` sidecars | positions the camera wrote, or a phone upload's; never shared albums or partner sharing |
| `--google-activity DIR` | Takeout `My Activity` | entries whose location is "From your device" (or Location History): a rough area, `accuracy_m` from the map zoom |
| `--iphone-backup DIR` | encrypted iOS backup (`--password-file`) | positions of photos the phone's own camera took |

## Tables
`tracks` holds each recording whole (`location.codec`), `points` the queryable stream (tracks thinned to one fix per 30 s).

## Merge
After loading, `duplicate_of` marks a recording that spends more than half its time inside another of the same sport
family (kept: the better source, then the longer). `points.used` marks the merged timeline: in each 5 minute window only
the best source present counts, in the order Garmin, Strava, iPhone photos, Google Photos, Google activity. Nothing is
deleted, so the rules can change and be re-run.

    SELECT at, lat, lon, source FROM location.points WHERE used ORDER BY at;

## Not yet
The Google Maps Timeline export from the phone (to be written against a real file).
