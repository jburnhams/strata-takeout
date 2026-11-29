# Reviews and activity notes (`strata-takeout-posts`, schema `posts`)

Short public writing that some exports hold beside a lot else, one row per item in the export's own terms. The cross-platform views are `unified.messages_all` and `unified.my_writing` (platform `posts`, every row the owner's).

```
strata-takeout-posts sync ACCOUNT [--maps FILE] [--strava FILE] [--amazon FOLDER] [--label L] [--force]
```

| source | file | what |
|---|---|---|
| `maps-review` | Takeout `Maps (your places)/Reviews.json` | GeoJSON features: date, star rating, place (`about`), review text (`body`); a rating without text is kept, the views leave it out |
| `strava-activity` | Strava `activities.csv` | the activity's own name (`title`, unless it is the app's "Morning Run" kind), description (`body`), private note (`note`); `about` the activity type |
| `amazon-review` | an Amazon export folder holding `Retail.CustomerReviews.ReviewsVersions*` | every edit of a review is a row there; each product's newest version is kept (`title`, `body`, `rating`, `about` the product) |

Each table row keeps the exported record in `raw`. Each source is fingerprinted on its own (size and newest mtime of its files, in `sources`): an unchanged one is skipped, a changed one replaces only that source's rows. `systemd/takeout-posts.service` (started by `OnSuccess=` of the inbox and extract units) takes `POSTS_ACCOUNT`, `POSTS_MAPS`, `POSTS_STRAVA` and `POSTS_AMAZON` from a drop-in (a blank one is skipped; `${VAR}` in the unit keeps a path with spaces, such as Takeout's `Maps (your places)`, one argument). Change a model → `strata-db -p posts revision -m "..."`, `strata-db -p posts check`.

In `unified.my_writing` a row is kind `post`, `detail` and `source` the source, `subject` what it is about, `text` the title, body and note joined by blank lines (rows with none of them are left out).
