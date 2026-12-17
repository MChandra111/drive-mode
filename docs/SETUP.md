# Drive Mode: setup and operating guide

The project overview is in the [README](../README.md). This page covers running your own copy.

Curvy-road **loops** around North Texas and Oklahoma that start and end in the same town, plus a map you can follow on the road: your position on the loop, spoken turns, "off the loop" warnings with a way back, and an offline map.

Plain HTML/JS, no build step. Map display: [MapLibre GL JS](https://maplibre.org) + [OpenFreeMap](https://openfreemap.org) tiles (no API key in the app). Route data is built ahead of time with TomTom Routing by a Python script.

```
index.html, css/, js/          the app (js/geo.js + js/nav.js are pure logic, tested)
data/loops.json                the loops: start, via points, times, blurb
data/routes/<id>.json          built routes: road geometry + turn list (made by the script)
scripts/build_loops.py         GPX import + TomTom -> data/routes, updates loops.json
gpx-inbox/                     drop .gpx files here; they become loops on the next push
data/gpx/                      imported GPX files
.github/workflows/             builds routes and deploys Pages on every push
sw.js, manifest.webmanifest    offline + "Add to Home Screen"
tests/                         node --test tests/*.mjs   and   python3 -m unittest discover tests
```

## 1. Put it on GitHub (Terminal, so every folder comes along)

Drag-and-drop on github.com tends to drop folders (and always skips the hidden `.github` folder), so push with git. In Terminal:

```bash
cd ~/Downloads && unzip -o drive-mode.zip && cd drive-mode
git init -b main
git add . && git commit -m "Drive Mode"
git remote add origin https://github.com/<you>/drive-mode.git
git push -f origin main        # -f replaces whatever is in the repo now
```
If git asks you to sign in, the easiest route is `brew install gh && gh auth login`, then run the push again.

## 2. Turn on Pages and the automatic route builder

1. Repo **Settings → Pages → Build and deployment → Source: GitHub Actions**.
2. Repo **Settings → Secrets and variables → Actions → New repository secret**:
   - `TOMTOM_KEY` = your TomTom key (required for routes)
   - `DRIVE_MODE_HOME` = `-96.7970,32.7767` (optional: times the drive from home to each start; this example is downtown Dallas; put your own here only, never in a file. Secrets stay private even though the repo is public)
3. **Actions** tab → *Build routes and deploy* → **Run workflow**. The first run builds all 17 loops (~75–110 TomTom requests), commits them to `data/`, and publishes the site at `https://<you>.github.io/drive-mode/`. Every later push does the same, but only for new or edited loops.

Build warnings (out-and-back stretches, toll roads in a GPX, loops outside your time limits) are in the Action's log and under **Route build notes** at the bottom of each loop's page (collapsed, so drivers aren't bothered). Drivers only see a short note when it matters to them, such as "About 14 mi of this loop is the same road out and back" or toll roads on the route.

## Adding routes from GPX

1. Export a GPX from Kurviger, GPX Viewer, Google My Maps, a friend's ride, etc.
2. On github.com, open the repo's **gpx-inbox** folder → **Add file → Upload files**, then pick the `.gpx` and commit. This works from the iPhone too, from Files.
3. About a minute later it's in the app: named from the GPX (or the file name), with the start town looked up and spoken turns from TomTom. The route **follows your GPX line**. The script asks TomTom to rebuild your exact line, checks how closely the result matches, and falls back to pinning it with via points every 1–3 km if needed. You get a warning if less than 95% matches. GPX routes aren't forced off tolls or highways (they follow what you drew), but toll roads get flagged.
4. Routes whose end is within ~500 m of the start count as loops; others are shown as **One way**.
5. Rename it or add a blurb by editing that loop in `data/loops.json` (pencil icon on GitHub). The file stays in `data/gpx/`.

### Building locally instead (optional)

```bash
export TOMTOM_KEY=your_key
python3 scripts/build_loops.py --pending   # times from home if DRIVE_MODE_HOME is set on this computer
git add data gpx-inbox && git commit -m "Build routes" && git push
```
`--pending` builds only new or edited loops; leave it off to rebuild everything; `--only <id>` for one; `--windingness high` for curvier waypoint loops. Waypoint loops cost 5–8 requests each (route, no-repeat route, gas stations in two halves, food, up to 3 U-turn fixes), GPX routes 4–6, +1 with home. Drives under an hour skip the food request.

The script avoids **out-and-back stretches** on waypoint loops where it can: it asks TomTom for the route as-is and again with "don't reuse roads", and keeps the second unless it's more than 25% slower. Then the **no U-turn rule**: wherever the route turns around (TomTom's own "make a U-turn" steps, or any spot where the line doubles back on itself, including on divided roads), the script works out which stop caused it. A stop within 1.5 km of the junction where the route left its way is moved back to that junction, so the route drives through instead of in and back out. The start and finish move at most 600 m, since drivers are sent to the start pin. Longer out-and-backs are kept when the road rates 3+ on the Curves scale (you can always drive further down it), or when OpenStreetMap shows something worth reaching near the end: a lake, river or dam, a park or nature reserve, a viewpoint, a beach or campground. That lookup uses the free Overpass service, not TomTom, and only runs for long straight out-and-backs. If it doesn't answer, the road is judged on curves alone. Otherwise the out-and-back is cut back to the junction. The same goes for **jogs**: spots where the route leaves a road, loops round a block, a lot or a roundabout and rejoins it heading the same way (from about 120 m of detour up to 4 km), usually because a stop sits just off the road (a pin in a town centre beside the highway, say). The stop moves back onto the road. A jog no stop explains gets an extra pin on the road itself, unless the detour is curvy. It reroutes up to 3 times and keeps a change only when it has fewer U-turns and jogs. Your `data/loops.json` is never edited; only the built route changes. Whatever repeats remain are listed as warnings. They usually come from via points that all sit on one road, or one placed on a dead end. Move that via point onto a different road in `data/loops.json` and push; only that loop rebuilds.

**Stops along the way.** Each build also lists up to 5 named places within 500 m of the route, for the drive card ("Along the way: Eisenhower State Park, Lake Texoma"): state and national parks, wildlife refuges and other protected areas, Corps of Engineers public use areas, lakes and reservoirs, viewpoints and marinas, from OpenStreetMap (one free Overpass request per drive, no TomTom). Parks come first, then lakes, viewpoints and marinas; they're shown in the order you reach them. Town parks, ponds and small lakes are left out. A drive built before stops existed gets them on the next build from its saved route, without a rebuild. If Overpass doesn't answer, the drive just has no stops line until a later build.

**Campground roads.** Each build asks OpenStreetMap (one free Overpass request) where the campsites and RV parks are. A road within 400 m of them is a campground road, and if 40% or more of it is, the whole road is. Numbered highways never are, and walk-in backcountry sites don't count. Bends there count a quarter toward Curves, and the speed limit is left out of the in-car view, because TomTom gives the 60-70 mph default instead of the posted limit. The town and campground stretches are saved in the route file (`town`, `camps`), so a change to the Curves score (`CURVES_VERSION`) re-scores every drive without rerouting it.

**Your say on out-and-backs.** Add `"keepOutAndBack": [2]` to a loop in `data/loops.json` to always keep the out-and-back at its 2nd via point, or `"cutOutAndBack": [3]` to always cut the one at its 3rd. Via points are numbered from 1, as in the build notes. These win over the curves and scenery checks. Edit the file on GitHub (pencil icon) and commit; only that loop rebuilds.

### Adding a stretch
A stretch is one road you drive end to end, in either direction. Add it to `data/loops.json` with `"kind": "stretch"`, `"isLoop": false`, a `start` and an `end` (plus `startName` / `endName`), and 1 to 3 `via` points on the road itself (not on a side street) to keep the route on it. The build routes it both ways (`data/routes/<id>.json` and `<id>-rev.json`), times the drive from home to each end, and skips gas stations. A stretch only shows in the app's **Stretches** tab if it's at least 15 minutes long, rates Curves 4 or 5 (town streets don't count), and its nearer end is within an hour and a half of home. Otherwise the build notes say which bar it missed. Each stretch costs about 4–10 TomTom requests.

### Adding or editing a waypoint loop
Edit `data/loops.json` (coordinates are `[lng, lat]`). Give it a unique `id`, a `start`, 2 to 4 `via` points along the good roads, and a `blurb`. Then push.

### A day trip
A whole day out that is longer than a loop: add `"dayTrip": true`. Drives are expected to take 30–165 minutes; a day trip may take up to 8 hours (`DAY_TRIP_MAX`) without a build warning, the app's drive-length slider never hides it, and its card says **Day trip**. One that ends somewhere else (`"isLoop": false` plus an `end` and `endName`) is timed from home at both ends, so the whole-trip time includes the drive home from the far end. Add `"area": "Spring, TX"` to a drive meant for when you're staying somewhere far from home: the app shows it (with an "Around Spring, TX" chip) when "Drive to the start" is set to any, however far it is, and the builder doesn't warn about the long drive there. Add `"allowRepeats": true` to skip the "don't reuse roads" attempt, when the only way to avoid a repeat is a zigzag through town streets. Add `"allowMotorways": true` to let it hop an interstate between its roads (every other drive avoids them; toll roads stay avoided). Add `"routeType": "fastest"` when the good roads are far apart: put via points on every road you want, and TomTom takes the plain highway between them instead of zigzagging over county roads looking for bends (its "thrilling" mode, the default). Mark the out-and-backs and short detours you mean to drive (a summit road, a loop through a town or park) in `keepOutAndBack`, or the U-turn and jog rules move those pins back onto the highway.

## 3. Set up the iPhone

1. Open the site in **Safari**, then Share → **Add to Home Screen**. Always launch it from that icon.
2. Settings → Privacy & Security → Location Services → **Safari Websites** → *While Using the App*, with **Precise Location** on.
3. Before you lose signal: open the loop, tap **Save map for offline**, and look at the map once so labels and fonts get cached too.
4. In the car: mount the phone, plug it in, open the loop, then **Start driving the loop** → **Start**. The screen stays awake while the app is open. Locking the phone or switching apps pauses tracking until you come back.

Try it at home first with **Preview drive** (simulated GPS at 15× speed). It plays the spoken cues.

## Getting to the start

- Tap **Start** more than about 500 ft from the first pin and the app finds the fastest way there, draws it in blue and speaks the turns. At the pin it switches to the loop by itself. Going to a stretch driven the other way leads to that direction's own start.
- It asks once. If you leave the blue line, an arrow points to the start; rejoin the line and the turns carry on. With no signal you get the arrow and the distance from the beginning.
- If you turn onto the loop partway, in its first half, and drive about 1,000 ft along it, the app carries on from there. **Skip to the loop** does it right away.
- None of the drive to the start counts as driving the loop.
- **Privacy:** that one request sends your position to OpenStreetMap's public routing server, run by the non-profit FOSSGIS, which keeps requests in its server log. It doesn't know live traffic and may use toll roads; for those, use **Directions to the start** on the loop's page instead.

## How following works

- Each GPS fix is matched to the nearest point of the loop, searching forward from where you were. Where the loop runs over the same road twice, your direction of travel picks the right pass.
- Spoken cues come about half a mile before a turn and again ~500 ft before it. Distances scale with speed.
- If you're more than ~150 ft off the line for 3 fixes, the banner turns red and points back to the loop **ahead** of where you left it, not to the finish, so a missed turn doesn't skip the fun part. **Route me back** opens Apple or Google Maps to that point. No TomTom key is needed in the app.
- Time left is the TomTom typical-traffic loop time, scaled by distance remaining.

## On the list and loop pages

- **Sort by** trip time, **Curviest** (each loop's *Curves* rating, 1–5, measures how much the road bends per mile (bends in town don't count, but town miles do), counting only bends that follow one another within 300 m and ignoring junction turns, so a straight road with the odd dogleg rates low. No single mile can add more than 120 degrees, an out-and-back's bends count once, and bends on campground roads count a quarter; the card also shows how many of the miles are curvy), or **Nearest** (asks for your location once, straight-line distance).
- **Gas along the way** and the longest stretch without gas, on longer loops (stations within ~5 min of the route, looked up when routes are built).
- **Pit stops**: at most two per drive, picked when routes are built. *Last gas*: the station before the longest stretch with none, when that stretch is 40+ mi or 45+ min. *Food about halfway*: one restaurant within ~5 min of the route, 30–70% of the way round, on drives of an hour or more; local sit-down places beat chains, chains beat fast food (TomTom has no ratings, so "good" means local). Both are on the drive page and get one spoken heads-up about a mile before. A drive built before pit stops existed gets them on the next build from its saved route (2–3 TomTom requests, no reroute).
- **Construction** reported along the drive, by road and mile, from TomTom's live traffic data (road works and lane closures). Checked when the site is published and four times a day (`scripts/construction.py`, ~1 TomTom request per route each time). TomTom's list changes through the day, so works stay for 3 days after they were last listed, with that date. It can still miss new or small works. Hidden if the last check is over 4 days old.
- **Sunset heads-up** when you'd finish after dark, or when it's already dark.
- **Drive history**: finishing a loop marks it driven (or tap *Mark as driven*); *Hide loops I've driven* shows what's left. Stored on this phone only.
- **Continue a drive**: if the phone closes the app mid-loop, reopen it within 12 hours and tap *Continue* to pick up where you were. Tapping *End* twice forgets it.
- **Speed limit** on the drive screen, next to your speed, from TomTom's map data (saved when routes are built, so it can be missing or out of date). If you stay 5+ mph over for a few seconds, your speed box turns red. It's visual only: no sounds.

## Other buttons

- **Open in Maps / Open exact route in Google Maps**: pins Google to the curvy route with 9 coordinate waypoints. Open it in the Google Maps **app**, because mobile browsers only take 3 waypoints. Google can still drift slightly between pins.
- **Directions to the start**: Apple or Google Maps (choose at the bottom of the main page).
- **Save GPX file**: for Kurviger or GPX Viewer. On iPhone it opens the share sheet.

## Updating the app on your phone

After changing app files, bump `VERSION` in `sw.js` (e.g. `dm-shell-v2`) so phones fetch the new version. Loop data updates on its own whenever you have signal.

## Credits

Map data © OpenStreetMap contributors, tiles by OpenFreeMap / OpenMapTiles. Routes by TomTom.
