# Curve-taste model: roadmap and log

**Goal:** the route builder judges how good a road (and a chain of curves) is the way the owner would, so it can find great roads, build loops that spend most of their time on them, and skip the rest. Trained on the owner's own ratings from driving. It's for the owner only, for now.

**Owner's standing preference:** prefer **wooded and mountain/hill roads** where possible: roads through trees and over changing terrain, over open farmland, even at similar curviness. Treat this as a starting prior: weight it in discovery and scoring from day one, and let ratings adjust how strongly.

**Hills count double on stretches.** A stretch is driven both ways, and a hill is fun both uphill and downhill, so the hillier a road is, the more it should count toward qualifying and ranking as a stretch: weight elevation change more heavily for stretches than for loops.

**How to use this file:** read it at the start of any session on route quality, discovery or ratings. Before the session ends, add a dated entry to the log at the bottom and update "Where we are".

## Where we are
- Phase 0 done. **Phase 1 (road discovery) built:** `scripts/discover_roads.py` (PR 11, merged). Run it by hand:
  `python scripts/discover_roads.py --bbox=-98.0,32.75,-96.5,34.0 [--for stretches]` → `discovery/<name>.html` (map), `.geojson`, `.txt` (ranked list). Output and the Overpass/terrain/tree-cover cache (`.cache/discover/`) are gitignored.
- **Wooded now uses real tree cover** (ESA WorldCover 10 m, read straight from its Cloud-Optimised GeoTIFFs on AWS; PR 12, merged). On the test box the median section is 6% wooded, 12% of sections are 50%+, Park Road 20 is 84%, open Denton County farm roads (FM 1385, FM 428) 6–9%.
- **Phase 2 (ratings capture) built** (PR 14, merged): `data/ratings.json` (empty so far) and `scripts/ratings.py`, which adds a section rating from a route plus a mile range or road name (or a discovered section by rank or OSM way id), fills in its coordinates and features, and validates the file. See "How to rate after a drive" below.
- **Rating in the app** (PR open): after a drive (End, or the Rate the roads button when it finishes) the app lists the drive's roads with 👎 Skip it / 👍 Good / 🔥 Loved it (scores 2 / 4 / 5), quick reasons and a short note. Saved on the phone; Share sends a file that `python scripts/ratings.py import <file>` turns into entries. Also on every route page and in the list's settings.
- Next: **drive and rate** (10–20 sections, a mix of good and bad) so Phase 3 hand-tuning has something to work from; and/or hand-build loops and stretches from the top discovered sections.
- **In-town drives pushed out** (PR 13, merged): a second town signal, the built-up share of the land within 3 km (WorldCover class 50, water left out), halves the score for every 8 points over 8%. Heron Dr, Comanche Trail, Ridgmar Blvd, Cahoba Dr, White Rock Lake's Lawther Dr and Victory Circle fell from the top 40 to #90–600+; Park Road 20, Preston Bend Rd, Texoma Park Rd and Isle du Bois stay in the top 20.
- **New drives from discovery** (PRs 15–18 merged, Dec 6): four loops and one stretch around top sections no route covered. Checked against their sections after building: `loop-eisenhower` drives all of Park Road 20 and Cooks Corner/Georgetown (Curves 5); `loop-red-river` all of CR 435, CR 408, CR 471 (Curves 3); `loop-kingston` Texoma Park Rd, Alberta Creek, Little Rd and Shay Cut-Off through to US 377 (Curves 3); `loop-isle-du-bois` the Isle du Bois park road, PW 4153 and CR 2255 (Curves 4); `stretch-cr343` CR 343 + FM 922 (Curves 4, 65 min from home; shows once the 90-min stretch limit is in). They're the first drives to rate in Phase 2.
- **Interesting stops added** (PR open): discovery counts named parks and protected areas, Corps public use areas, lakes, viewpoints and marinas within 1 km of each section and gives a small bonus (up to +0.15, vs +0.6 for wooded or hills). Built drives list up to 5 within 500 m as `stops`, shown on the card as "Along the way: ...". The top 20 on the test box keeps the same 20 roads (top 60 moves 1.7 places on average, at most 8). Its weight is hand-set; ratings should set it later.
- Known gaps in Phase 1: Hills come from AWS Terrain Tiles (SRTM, ~32 m pixels), so road cuts and small rises are smoothed. Lake-community roads on a town's edge (Lake Weatherford's East/West Lake Dr, 12% built) are only mildly penalised. Many Texas county roads are tagged `highway=residential` in OSM and are dropped by the residential rule.

### Phase 1 ranking (hand-set, `scripts/discover_roads.py`)
`score = curve × (1 + 0.6·wooded + 0.6·hills + 0.15·stops) ÷ 2^(maze + town + built)`; for `--for stretches` the hills weight is 1.2.
- curve = 0.6 × min(deg/mi ÷ 80, 1.5) × min(miles ÷ 2, 1) + 0.4 × min(longest curvy run ÷ 2 mi, 1). Bend per mile is the builder's sequenced measure; short sections count less.
- wooded = share of 50 m samples with trees alongside: at least 30% of the land within 30 m (a 7×7-pixel square of ESA WorldCover 2021, class 10 "tree cover") is trees, so a belt of trees on one side counts. Only the 1024-px COG tiles the roads cross are fetched (HTTP range reads, ~70 kB each; ~300 tiles, about a minute, for the test box), cached in `.cache/discover/worldcover/`. If WorldCover can't be reached (or `--no-trees`), it falls back to the share inside OSM `landuse=forest` / `natural=wood`. hills = min(climb + descent ft/mi ÷ 200, 1); flat North Texas is ~40, Eisenhower's Park Road 20 ~235.
- maze = (residential side streets per mile − 2) ÷ 4, at least 0. town = (road junctions in the 3×3 km around the road − 20) ÷ 20, at least 0 (country roads 0–6, Legacy Dr 30–70).
- built = (built-up share of the land within 3 km − 0.08) ÷ 0.08, at least 0. WorldCover class 50 over land only (class 80 water left out, so a lake doesn't dilute the town beside it), averaged over windows every 1 km along the road; counted on a cached ~250 m grid (5×5 pixels a cell), so it adds ~20 s and a few extra tiles. Test box: rural roads 0–7%, median section 40%, Park Road 20 3%, Heron Dr 20–33%, Ridgmar 45%. A 30 m–1 km window didn't separate them: Heron Dr / Las Vegas Trail is lake and trees on both sides (4% built within 250 m, like Park Road 20), and the town only shows 2–3 km out. Without tree cover (`--no-trees`) there's no built signal.
- stops = min(different stops within 1 km ÷ 3, 1). A stop is a named state/national park or other protected area, a Corps "Public Use Area", a lake or reservoir, a viewpoint or a marina (`stop_kind()` in `build_loops.py`; town parks, ponds, small lakes and NRCS "Soil Conservation Service Site N" stock ponds left out; a state park's units count once). One extra Overpass pull per tile (`stops_*.json` in the cache, outlines thinned to ~50 m: Lake Texoma's 45k points would make it 2.5 MB a tile). Test box: 269 stops, 22% of sections have one, 2% have three or more.
- Dropped: unpaved, private, unnamed, freeway frontage/access roads; residential and service streets aren't fetched.

## Why
North Texas loops are only ~30–38% curvy: a curvy section, then straight farm roads with right-angle turns to close the loop. The 1–5 Curves rating averages over the whole loop and hides that. Taste also isn't geometry alone: Argyle's miles 8–10 score as curvy but are a maze of Copper Canyon subdivision streets (Summit, Knollridge, Woodglen, Woodland, Copper Woods).

Baseline, Dec 2026 (1-mile chunks with ≥50 deg/mi of sequenced bend):

| Route | Curvy miles | Curves |
|---|---|---|
| FM 455 stretch | 9 of 17 (53%) | 5 |
| Glen Rose (FM 205 & FM 51) | 12 of 32 (38%) | 4 |
| Arbuckles | 15 of 42 (36%) | 5 |
| Argyle & Copper Canyon | 7 of 20 (35%) | 4 |
| Preston | 15 of 43 (35%) | 4 |
| Talimena | 37 of 113 (33%) | 4 |
| Celina–Weston | 11 of 37 (30%) | 4 |
| Everything else | 6–24% | 1–3 |

## Phases

### 1. Road discovery (no TomTom)
A standalone script (not part of the automatic build) that pulls the road network for an area from OpenStreetMap, splits it into road sections between junctions, scores each with the current curve measure, and lists the best sections within an hour of home, with a map preview.
- Overpass is slow and flaky: cache the pull to a file, query by tiles; consider a downloaded extract if needed.
- Filter what OSM can tell us: unpaved (`surface`), private/no access, residential (`highway=residential`, `service`).
- Output feeds Phase 2 (hand-built loops) and the Stretches tab.
- Home stays secret: run with the home location from an env var or argument, never written to files or sent out; query by a generous bounding box rather than a point.

### 2. Ratings capture
- `data/ratings.json` in the repo (it's the training data, so it's versioned). Draft entry:
  `{"date": "2026-12-14", "route": "loop-argyle", "fromM": 12800, "toM": 16100, "score": 2, "why": "subdivision maze, stop signs", "tags": ["residential"]}`
  `fromM`/`toM` are metres along the built route (stable enough when tied to the route's build hash; also store the section's coordinates so ratings survive rebuilds).
- Rate **sections**, not whole loops. Start simple: the owner tells Claude after a drive, Claude writes the entries. Later: a quick post-drive prompt in the app ("How was FM 1830? 👍 👎") that saves a file the owner can commit, or "tap a road on the map to rate it".
- Overrides for what map data can't see: `avoidRoads` / `preferRoads` (bad pavement, a great view). Fixed, never learned away.

#### `data/ratings.json` (built, Phase 2)
`{"version": 1, "note": "...", "ratings": [entry, ...]}`, written by `scripts/ratings.py` (indent 1, each coordinate list on one line, LF). An entry:

| Field | |
|---|---|
| `id` | `"<date>#<n>"`, unique |
| `date` | day driven, `YYYY-MM-DD` |
| `source` | `"route"` (a section of a built route) or `"discovery"` (a discovered section not in a route yet) |
| `route`, `direction` | route ratings only: the loop/stretch id; `"fwd"`/`"rev"` for stretches (required), none for loops |
| `fromM`, `toM` | route ratings only: whole metres along the route as built then |
| `buildKey` | route ratings only: the route's `buildKey` from `loops.json` when rated. If it has changed since, `fromM`/`toM` may be off (`check` warns); the coordinates still hold |
| `road` | the road name asked for, or the discovered section's name (optional) |
| `coords` | the section's line, `[[lng, lat], ...]`, 5 decimals: what the rating is really about, so it survives rebuilds |
| `osmWays` | OSM way ids: required for discovery ratings; on route ratings, the ways of any discovered sections that match it |
| `score` | 1–5 (1 never again, 3 fine, 5 the reason to go) |
| `why`, `tags` | free text; lower-case-hyphenated tags |
| `features` | `miles, degPerMi, curves, curvyMi, longestRunMi, wooded, builtUp, hillsFtPerMi, reliefFt, sideStreetsPerMi, townJunctions` (null when not available) |
| `featuresFrom` | where they came from: `route` (geometry), `worldcover`, `terrain`, `discovery` (matched discovered sections; the only source of side streets and town junctions for route ratings) |

Suggested tags (free to add more): `sweepers`, `tight`, `rhythm`, `hills`, `wooded`, `open`, `view`, `water`, `residential`, `town`, `traffic`, `stop-signs`, `rough-pavement`, `straight`, `boring`.

#### How to rate after a drive
**In the app (the quick way).** When a drive finishes, tap **Rate the roads** (or End after driving some of it; or Rate the roads on the route page any time). Each road of the drive is listed in order with its miles; tap a road to see it on the map. Tap 👎 Skip it (2), 👍 Good (4) or 🔥 Loved it (5), then any reasons (they save as tags: Good curves `sweepers`, Tight turns `tight`, Hills `hills`, Trees `wooded`, Views `view`, Too straight `straight`, Town `town`, Traffic `traffic`, Stop signs `stop-signs`, Rough road `rough-pavement`) and an optional note. Tap the same score again to take it back. Runs of short streets in a row (a subdivision) are one entry. Ratings stay on the phone (`localStorage` `dm-ratings`) until shared: **Road ratings → Share** (bottom of the rate page and the list's settings) sends `drive-mode-ratings-<date>.json`; Copy puts the same JSON on the clipboard. Then Claude runs:
   `python scripts/ratings.py import drive-mode-ratings-2026-12-14.json` (`--dry-run` first, `--offline` to skip WorldCover/terrain)
   It validates each rating, fills in coordinates and features exactly as `add` does, skips ones already in the file and updates a section rated again the same day with a new score or note. If the route was rebuilt since, it uses the coordinates the app saved and keeps the old `buildKey` (so `check` warns that `fromM`/`toM` may be off). Then `list`, `check` and commit as below; the owner can Clear the phone's ratings once they're in.
   The export is `{"kind": "drive-mode-ratings", "version": 1, "exportedAt", "ratings": [{date, route, direction (stretches), fromM, toM, buildKey, road, score, why, tags, coords}]}` (`js/ratings.js`).

**By telling Claude.** The owner tells Claude how it went ("Argyle: FM 1830 was great, 5, the climb and sweepers; Copper Canyon streets a 1, stop signs"). Claude:
1. Finds each section: by road name from the route's turn list, or by miles along the route (`#/drive/<id>/sim` or the route file to check where). If a road comes up twice, the script lists the mile ranges; pick one with `--nth`.
2. Adds one rating per section the owner mentioned (rate what they talked about, don't invent scores for the rest):
   `python scripts/ratings.py add --route loop-argyle --road "FM 1830" --score 5 --why "climb and sweepers" --tags hills,sweepers`
   `python scripts/ratings.py add --route loop-argyle --miles 8.3-10 --score 1 --why "subdivision streets, stop signs" --tags residential,stop-signs`
   Stretches: add `--rev` for the way back. A discovered road: `--discovery discovery/<name>.geojson --rank N` (or `--way <OSM id>`). `--dry-run` shows the entry first; `--offline` skips WorldCover/terrain.
3. Runs `python scripts/ratings.py list` and `check`, reads the list back to the owner in a line or two, and commits `data/ratings.json` (PR as usual).

### 3. Hand-tuning (first ~10–20 ratings)
Too little data to fit anything. Each rating with a "why" → Claude adjusts weights/rules and explains the change here. Re-score all routes after each change and record which ratings it now agrees with.

### 4. Fitted model (~30–50 rated sections)
Simple, inspectable: logistic or linear regression (or a small ranking model) over the features below, fitted to the ratings. Must stay standard-library Python or a tiny dependency the Action can install. Report feature weights and hold-out agreement here each time it's refit.

### 5. Automatic loop design (later, if hand-built loops still fall short)
Search for loops that chain high-scoring sections with the shortest connectors, within time limits; check candidates with TomTom (budget: a few hundred requests per run, well under 2,500/day).

## Features (candidates)
- Sequenced bend per mile (current Curves measure); bend sharpness mix (sweepers vs hairpins); longest unbroken curvy run
- Turns per mile from route instructions (high = maze); stop signs/lights (OSM `highway=stop`, `traffic_signals`)
- Road class (`highway=*`), speed limit, lanes, surface
- Town vs countryside (TomTom URBAN sections; OSM `landuse=residential`)
- **Wooded:** share of the road with trees alongside (ESA WorldCover 10 m; OSM `landuse=forest`, `natural=wood` as a fallback). NLCD tree canopy % (US only, 30 m) is an option if 10 m land cover proves too coarse a yes/no. Owner preference, weight it from the start
- **Hills/mountains:** elevation change and grade along the road (needs a DEM source, e.g. SRTM or USGS 3DEP tiles). Owner preference, weight it from the start; until elevation data exists, proximity to OSM `natural=ridge`/`peak` or named hills is a rough stand-in
- **Interesting stops** (built, Dec 2026): named state/national parks and other protected areas, Corps of Engineers public use areas, lakes and reservoirs, viewpoints and marinas near the road (OSM, the tags `stop_kind()` in `build_loops.py` accepts). Discovery counts them within 1 km of a section and adds a small bonus (`W_STOPS` 0.15 at 3+ stops, vs 0.6 for wooded and hills); built drives list up to 5 within 500 m as `stops` on the card. The owner's rule: the drive comes first, so stops add to a road but never outweigh curves. Hand-set for now; **its weight should come from ratings** (does a rated section near a park or lake score higher than its curves predict?)

## Open questions
- What exactly makes a chain of curves good for the owner: rhythm (evenly spaced), sharpness, elevation, sightlines?
- Is a short brilliant section worth a long straight approach? (Trade-off between curvy share and peak quality.)
- How to show it in the app: "Curvy for 7 of 20 mi" and curvy sections drawn in a different colour were proposed; not built yet.

## Log
- **2026-12-06:** Phase 2, in-app rating. A Rate the roads page (`#/rate/<id>[/rev]`, `js/ratings.js` for the pure parts) lists a drive's roads from its turn list: turns merged by road (route number first, so `W FM 455` and `Main St` signed FM-455 are one road), pieces under 0.75 mi dropped unless they're part of a run of short streets of 0.75 mi or more (Argyle's Summit / Knollridge / Woodglen maze shows as one entry), at most 10 (longest kept). A rough bend-per-mile hint marks curvy ones; the real features come from `ratings.py` on import. Three buttons rather than two, so the data has some spread: 2 / 4 / 5 (a 1 or 3 still needs a chat). Ending a real drive after 0.75+ mi opens the page; finishing shows a gold Rate the roads button. `ratings.py import` checked end to end on two Argyle sections: FM 1830 183 deg/mi, 77% wooded, 97 ft/mi. 5 new Python tests, 4 JS tests (`tests/ratings.test.mjs`).
- **2026-12-06:** Interesting stops. The owner asked for parks, lake views and viewpoints to count, but never above the drive itself. Discovery: a stops count within 1 km (0.15 bonus at 3+, a quarter of the woods or hills weight). Test box, top 20 before → after: the same 20 roads. Park and lake roads move up a few places: Preston Bend #8 → #5, Texoma Park Rd #14 → #10, Isle du Bois #19 → #13, Sunset Bay Dr (Lake Bridgeport) #17 → #14. CR 317, FM 697, CR 4127 and CR 341, with no stops, slip 2–3 places. Park Road 20 stays #1 (Eisenhower SP, Lake Texoma, Buttonbush Scenic Point). The first run counted NRCS flood-control stock ponds ("Soil Conservation Service Site 17 Reservoir"), which pushed FM 545 and CR 341 up for nothing; they're filtered out now. Built drives: `stops` in `loops.json` (up to 5 within 500 m, parks first, listed in driving order), filled for existing drives from their saved routes. That's one Overpass request each and no TomTom, so `BUILD_VERSION` stays 9. Open: should the weight come from ratings? Compare rated sections near a park or lake with what their curves alone predict.
- **2026-12-06:** Phase 2, ratings capture, built. `data/ratings.json` (schema above, empty) and `scripts/ratings.py` (`add`, `list`, `check`; standard library). A route rating stores the section's own coordinates as well as metres along the route and the route's `buildKey`, so ratings outlive rebuilds. Features reuse `discover_roads.py`: bend per mile and curvy runs from the coordinates, wooded and built-up from WorldCover, hills from terrain tiles (all reachable locally from Python; checked on the FM 455 stretch back the other way: 90 deg/mi, 19% wooded, 79 ft/mi), and side streets / town junctions borrowed from matching `discovery/*.geojson` sections (within 30 m along 80% of their length), since a TomTom route has no OSM node ids. `discover_roads.py` now writes each section's `osmWays` to its GeoJSON so a discovered road can be rated by way id (rerun it to refresh older `discovery/` files). Road names match on street or route number (`FM 455` finds `W White St` signed FM-455). 18 new tests.
- **2026-12-06:** Owner raised the stretch drive-to limit from 60 to 90 min (`STRETCH_APPROACH_MAX`), so `stretch-cr343` (65 min) shows. Owner asked whether "park" means we now favour stops: no, the parks are just where the curvy roads are (Park Road 20, Isle du Bois, PW 4153); the target is still the drive itself. Stops only steer the route.
- **2026-12-06:** Re-checked Kingston after PR 18 (owner chose to merge it): Texoma Park Rd north via Park Area 300, Alberta Creek, Little Rd, Shay Cut-Off through to US 377; Curves 3, 70 min. All out-and-backs are the kept ones, plus a 3.9 km bit of Enos Rd near Little Rd.
- **2026-12-06:** Re-checked after PR 17. PW 4153 now 100% both sections; Kingston drives Shay Cut-Off through to US 377 (100%), but the U-turn rule moved the Texoma Park Rd north stop back to the junction this time (it was kept as a curvy road last build), so that half is 0% and Curves fell to 2. Builds aren't stable for out-and-backs the rule decides itself; PR 18 adds via 1 to `keepOutAndBack`. Lesson: mark every intended out-and-back kept, curvy or not.
- **2026-12-06:** Re-checked after PR 16. Park Road 20 100% / 88%, Cooks Corner 100%, Isle du Bois park road 99%, Alberta Creek 100%, Texoma Park Rd north 60% (TomTom loops round Park Area 300 and comes back; curvy, kept). Eisenhower Curves 3 → 5, Kingston 1 → 3, Isle du Bois 3 → 4. Two leftovers: PW 4153 is reached from its north end, so a stop near that end drove only 31%; and Kingston now turns round on Shay Cut-Off and drives Enos Rd twice (10 km) where the first build went on to US 377. PR 17: PW 4153 stop at its south end, Kingston stop on US 377 past Shay Cut-Off. Lesson: a dead-end stop belongs at the end away from where the route comes in, which isn't always the end the section is listed from.
- **2026-12-06:** Checked the first build of the discovery drives against their sections (route within 60 m of each section point). Red River: CR 435, CR 408 and CR 471 all 100%, Curves 3, no warnings. Missed: Park Road 20 0% (the stop on it, a dead end in the park, was moved back to the gate by the U-turn rule), PW 4153 0% (same), Cooks Corner west half (43%), Texoma Park Rd north half 0% (the route came in on McDuffee Rd and drove only 2.1 km of Alberta Creek; Curves 1), Isle du Bois park road 56%. Section ids in the PR 15 notes were midpoints, which is why the dead-end stops fell short. Fix: stops near the far end of each dead-end section with `keepOutAndBack`, a stop at each end of Cooks Corner, and a stop on Texoma Park Rd north of McDuffee. `stretch-cr343` builds fine (Curves 4, 25 min) but is 65 min from home at its near end; left as is for the owner to decide. Lesson for Phase 5: put dead-end stops at the far end of the section and always mark them kept.
- **2026-12-06:** Hand-built drives from discovery. Ran both rankings on the test box and checked which top-60 sections lie within ~100 m of a built route: Preston Bend, CR 341 and FM 455 are covered; Park Road 20 only 3% (`loop-preston` takes Eisenhower Rd round the park). Grouped the uncovered top sections into clusters and laid loops with OSRM (in-app browser) and TomTom (no unpaved sections reported on the county roads; Park Road 20 routes straight through the park). Dropped: Ira Ward Lane (#4) and High Point Church Rd (#28), both dead ends; the Lake Weatherford and Lake Worth lake streets (town edge, far west). Texoma Park Rd and Isle du Bois are dead ends, so they're kept out-and-backs (`keepOutAndBack`). CR 343 alone is 14 min by TomTom, under the 15-min stretch bar, so the stretch adds hilly FM 922 (125 ft/mi). Open question this tests: Red River's curvy county roads need ~35 mi of FM 1201 and US 82 to reach and close (OSRM 82 mi); is that worth it?
- **2026-12-06:** Town penalty from built-up land. Tree cover pushed Fort Worth's leafy lakeside streets into the top 10 (Heron Dr #3, Comanche Trail #6) because few roads meet them (the lake fills half the junction window). Tried WorldCover built-up share (class 50) at 250 m, 500 m and 1 km: only Ridgmar and Victory Circle stood out. Land-only (water left out) at 2–3 km separated them: town drives 18–45%, park roads 3–7%. Chose 3 km, halving every 8 points over 8% (on top of the junction penalty). Result on the test box: the top 60 is all rural; Heron Dr / Las Vegas Trail #90, Comanche Trail #281, Victory Circle #354, Heron Dr #409, Lawther Dr (White Rock) #452, Cahoba #547, Ridgmar below #600. Park Road 20 now #1, Preston Bend #8, Texoma Park #14, Isle du Bois #19. Also dropped: Barnes Bridge Rd (Mesquite, 33%), CR 364 (14%). East/West Lake Dr at Lake Weatherford fell #1 → #18 (12%). OSM `landuse=residential` was not needed (it would have cost a new Overpass pull).
- **2026-12-06:** Wooded from real tree cover. OSM woods gave 0% almost everywhere in North Texas. Now `discover_roads.py` reads ESA WorldCover 2021 (10 m, free, public S3) directly: a minimal standard-library GeoTIFF reader (tiled, Deflate, 8-bit; tested on synthetic COGs) range-reads only the tiles the roads cross. Chose it over NLCD (served through WMS/large downloads, needs a GeoTIFF library or rendered colours) and over tile services (Terrascope WMTS reset the connection). Test box: 298 tiles, ~1 min first time. Wooded spread: 39% of sections 0%, median 6%, top decile 55%+. Park Road 20 100% / 84% across its sections, Preston Bend Rd 98%, Isle du Bois park road 87%, CR 343 in the Cross Timbers 53%; FM 1385 6%, US 380 7%, FM 455 13%. Top 10 now: East/West Lake Dr (Lake Weatherford), PR 20, Heron Dr (Lake Worth), CR 317, CR 435, Comanche Trail, CR 408, Cooks Corner Rd, CR 343, East Lake Dr. The Lake Worth streets are a town-penalty gap, noted above.
- **2026-12-05:** Phase 1 built: `scripts/discover_roads.py`. First run on the area the existing loops cover (`--bbox=-98.0,32.75,-96.5,34.0`, 30 tiles, ~1 h to fetch the first time): 92k OSM ways → 6,413 named sections of 0.5 mi or more. Before the maze and town penalties the top 10 was half subdivision and city drives (Heron Dr, Comanche Trail, Saint James Dr, DFW's Rental Car Dr); with them, the top 40 is mostly rural: CR 435 and CR 408 near the Red River, Park Road 20 (Eisenhower SP), Texoma Park Rd, FM 697, FM 1830, FM 455, FM 545, Fruitland Rd, Isle du Bois park road. Known loop roads (FM 455, FM 1830) show up, which suggests the measure works. Overpass: only overpass-api.de (slow, ~40 s queue) and the maps.mail.ru mirror worked; private.coffee and kumi returned errors.
- **2026-12-05:** Owner asked that the model prefer wooded and mountain/hill roads where possible; added as a standing preference and two features. Hilliness gets extra weight for stretches, since a hill is fun both up and down.
- **2026-12-05:** Project set up. Owner chose to train the model on their own section ratings, hand-tuning first, fitted model once there's enough data. Curves rating already tightened (sequenced bends; Lucas & Parker removed as mostly straight). Argyle flagged: miles 8–10 are subdivision streets that score as curvy.
