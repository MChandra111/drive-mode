# Curve-taste model: roadmap and log

**Goal:** the route builder judges how good a road (and a chain of curves) is the way the owner would, so it can find great roads, build loops that spend most of their time on them, and skip the rest. Trained on the owner's own ratings from driving. It's for the owner only, for now.

**Owner's standing preference:** prefer **wooded and mountain/hill roads** where possible: roads through trees and over changing terrain, over open farmland, even at similar curviness. Treat this as a starting prior: weight it in discovery and scoring from day one, and let ratings adjust how strongly.

**Hills count double on stretches.** A stretch is driven both ways, and a hill is fun both uphill and downhill, so the hillier a road is, the more it should count toward qualifying and ranking as a stretch: weight elevation change more heavily for stretches than for loops.

**How to use this file:** read it at the start of any session on route quality, discovery or ratings. Before the session ends, add a dated entry to the log at the bottom and update "Where we are".

## Where we are
- Phase 0 (this file, CLAUDE.md) done. Next: **Phase 1, road discovery.**
- PR 7 (out-and-backs found in pieces, Texoma/Arbuckles/FM 455 fixes) may still be open: check before building on `find_spurs`.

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
- **Wooded:** share of the road through forest (OSM `landuse=forest`, `natural=wood`; tree cover datasets later). Owner preference, weight it from the start
- **Hills/mountains:** elevation change and grade along the road (needs a DEM source, e.g. SRTM or USGS 3DEP tiles). Owner preference, weight it from the start; until elevation data exists, proximity to OSM `natural=ridge`/`peak` or named hills is a rough stand-in
- Distance to water, parks, viewpoints (Overpass, already used for scenery)

## Open questions
- What exactly makes a chain of curves good for the owner: rhythm (evenly spaced), sharpness, elevation, sightlines?
- Is a short brilliant section worth a long straight approach? (Trade-off between curvy share and peak quality.)
- How to show it in the app: "Curvy for 7 of 20 mi" and curvy sections drawn in a different colour were proposed; not built yet.

## Log
- **2026-12-05:** Owner asked that the model prefer wooded and mountain/hill roads where possible; added as a standing preference and two features. Hilliness gets extra weight for stretches, since a hill is fun both up and down.
- **2026-12-05:** Project set up. Owner chose to train the model on their own section ratings, hand-tuning first, fitted model once there's enough data. Curves rating already tightened (sequenced bends; Lucas & Parker removed as mostly straight). Argyle flagged: miles 8–10 are subdivision streets that score as curvy.
