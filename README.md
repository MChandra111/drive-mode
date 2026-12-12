# Drive Mode

**Curated back-road loops for people who drive for fun, with turn-by-turn guidance that keeps working when cell signal doesn't.**

[**Open the live app →**](https://mchandra111.github.io/drive-mode/) &nbsp;·&nbsp; built for iPhone, installable as a home-screen app

---

## Why it exists

Regular navigation apps are built to get you somewhere *fast*. That's the opposite of what you want on a Sunday drive. Ask Google or Apple Maps for a scenic loop and you get highways, or a route that drives down a road and straight back up it.

Drive Mode turns that around. It's a set of hand-picked **loops** around North Texas and southern Oklahoma, each starting and ending in the same town and sticking to curvy two-lane roads, plus an in-car view to follow them. Pick a loop that fits the time you have, tap **Start**, and drive. The phone tells you where to turn and warns you when you leave the loop. It keeps working on the rural roads where signal drops out.

**Typical use:** "I have two hours this afternoon. What's the twistiest loop near me, is there gas on the way, and will I be back before sunset?" The app answers all of that before you leave the driveway.

## Features

**Finding a drive**
- **17 loops** from about 40 minutes to 2¼ hours, sortable by trip time, **curviness** (a 1–5 rating computed from road geometry) or **distance from you**
- **Stretches**: single roads worth driving end to end, either way (pick the direction). The bar is high: at least 15 minutes, Curves 4 or 5, within an hour and a half of home
- **Trip notes written for drivers**: gas stations along the route and the longest stretch without one, toll or highway segments, and a sunset warning if you'd finish after dark
- **Drive history**: finished loops are marked, and you can hide the ones you've done

**On the road**
- **Live position** that glides smoothly along the route between GPS fixes, with a camera that turns with your heading
- **Guides you to the start** by the fastest way when you tap Start somewhere else, then hands over to the loop
- **Spoken turn-by-turn cues**, timed for your speed
- **Off-route detection** that points you back to the loop *ahead* of where you left it, so a missed turn doesn't skip the best part
- **Speed limit display**; your speed turns red when you're well over it, as in Google Maps
- **Works offline**: save a loop's map before you lose signal
- **Resume** an interrupted drive within 12 hours
- **Day and night themes** that switch automatically at sunset, with large touch targets and a landscape layout for car mounts

**Route quality (handled when routes are built, not on the phone)**
- **No needless repeats.** Each loop is routed twice, once normally and once avoiding roads it has already used. The cleaner route wins unless it's much slower.
- **No pointless U-turns or side trips.** The build finds every turnaround, and every spot where the route ducks off a road (round a block, into a cul-de-sac or lot, all the way round a roundabout) and straight back onto it. It works out which waypoint caused it and moves that waypoint back onto the main road; where no waypoint is to blame, it pins the route to the road. Long dead-end roads are kept only if they're curvy or lead somewhere worth seeing (a lake, park or viewpoint, looked up in OpenStreetMap).
- **Bring your own route.** Drop a GPX file from any route planner into a folder and it becomes a loop on the next push, matched to real roads.

## Architecture

The app is fully static: all routing happens ahead of time in a GitHub Actions pipeline, so the phone needs no API keys and there's no backend to run.

```mermaid
flowchart TB
    subgraph Build["Build: GitHub Actions, on every push"]
        L["data/loops.json<br/>start + waypoints"] --> P["build_loops.py"]
        G["gpx-inbox/*.gpx"] --> P
        TT[("TomTom<br/>Routing & Search")] -->|"routes, speed limits,<br/>gas stations"| P
        OSM[("OpenStreetMap<br/>Overpass")] -->|"what's at the end<br/>of a dead end?"| P
        P --> Q["Route post-processing<br/>no-repeat · U-turn & jog fixes · curviness · driver notes"]
        Q --> R["data/routes/*.json"]
    end

    R -->|"commit + deploy"| GP["GitHub Pages<br/>static hosting"]

    subgraph Phone["iPhone: installable web app"]
        UI["app.js<br/>list · loop page · drive view"]
        NAV["nav.js<br/>map matching · cues · off-route"]
        LEAD["lead.js<br/>the way to the start"]
        GEO["geo.js<br/>geometry · sun position"]
        SW["Service worker<br/>offline app + map tiles"]
        UI --> NAV --> GEO
        UI --> LEAD --> NAV
        SW --> UI
    end

    GP --> UI
    GPS(("GPS")) --> NAV
    T[("OpenFreeMap<br/>vector tiles")] --> SW
```

**Design choices**
- **Precomputed routes** keep the app free to run and quick to load, and route quality is checked once, with tests, instead of on every phone.
- **Pure logic in its own modules.** Map matching, cue timing and geometry (`nav.js`, `geo.js`) are plain functions with no DOM access, so they're unit-tested on their own.
- **Incremental builds.** Each loop's definition is hashed, and a push rebuilds only the loops that changed. That keeps usage well inside TomTom's free tier of 2,500 requests a day.
- **Graceful degradation.** If TomTom or Overpass fails during a build, the site still deploys with the last good routes, and the build notes say what was skipped.

## Engineering notes

A few of the more interesting problems:

- **Map matching on loops that cross themselves.** A GPS fix near an intersection the loop passes twice could match either pass. The matcher searches forward from your last position and uses your direction of travel to pick the right one.
- **Finding out-and-backs from geometry alone.** The route is resampled every 25 m and indexed in a spatial grid. Points that sit close together but face opposite directions mark a stretch driven both ways, including on divided roads where the two carriageways are 25–35 m apart.
- **Rating curviness.** The road is split into individual bends (measured over 60 m chords so GPS noise doesn't count), and only bends that come in sequences, within 300 m of another, add up. A straight road with the odd dogleg scores low however long it is; sharp junction corners and town streets are left out too, so a grid of farm roads doesn't score as "twisty". Each mile can only add so much, so one knot of bends can't carry a long straight loop, and slow campground roads count for a quarter.
- **Smooth motion from once-a-second GPS.** The arrow is interpolated *along the route* every frame rather than in a straight line between fixes, so it follows curves instead of cutting them.

## Tech stack

| Layer | Technology |
|---|---|
| Front end | Vanilla JavaScript (ES modules), HTML, CSS. No framework, no build step |
| Maps | MapLibre GL JS, OpenFreeMap vector tiles (OpenStreetMap data) |
| Offline | Service worker and Web App Manifest (installable PWA) |
| Device APIs | Geolocation, Web Speech (spoken cues), Screen Wake Lock |
| Route building | Python 3, standard library only |
| Routing data | TomTom Routing and Search Along Route APIs |
| Way to the start | OSRM on FOSSGIS's public OpenStreetMap router |
| Place data | OpenStreetMap via the Overpass API |
| CI/CD | GitHub Actions → GitHub Pages |
| Tests | `node --test` (navigation and geometry), `unittest` (route building) |

**Running your own copy:** [docs/SETUP.md](docs/SETUP.md) covers setup, adding loops and GPX files, and how the route builder works in detail.

<sub>Map data © OpenStreetMap contributors · tiles by OpenFreeMap / OpenMapTiles · routes by TomTom</sub>
