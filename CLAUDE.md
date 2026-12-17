# Drive Mode: notes for Claude

Curated curvy-road loops and stretches around North Texas / southern Oklahoma, with an in-car view. One user (the owner) drives them; the app is for them first.

**Long-term project:** a curve-taste model trained on the owner's own driving ratings. Read [docs/taste-model.md](docs/taste-model.md) at the start of any session that touches route quality, Curves, discovery or ratings, and update its log before the session ends.

**One session per piece of work.** Keep each session to one phase or task so context and usage stay small. When a session's work is done (its PR is open):
1. Update "Where we are" and add a dated log entry in `docs/taste-model.md` (for taste-model work).
2. Propose the next step as a new-session card (`start_session`, `own_initiative`, `fresh`), with a brief that names the files, what done looks like, and whether an open PR must be merged first.
3. Don't start the next phase in the same session unless the owner asks.

## Layout
- `index.html`, `css/app.css`, `js/app.js` (UI), `js/nav.js` (map matching, cues, off-route), `js/geo.js` (geometry, sun): static PWA, vanilla ES modules, no framework, no build step. MapLibre GL + OpenFreeMap tiles.
- `js/lead.js`: the way to the start. Starting a drive away from the first pin asks OpenStreetMap's public router (FOSSGIS, no key) for one fastest path, once, and follows it with its own `LoopNavigator`; the route's navigator sees no fixes until the handover, so nothing on the way counts as driven. Pure, tested.
- `sw.js`: service worker. App files network-first (3 s, then saved copy), `data/` network-first, tiles cache-first.
- Save for offline: `js/tiles.js` (pure: corridor → tile list, size estimate), `js/offline.js` (downloads into the `dm-saved` cache, bookkeeping in localStorage `dm-offline`). `sw.js` reads `dm-saved` when the network can't answer; saved tiles are keyed without OpenFreeMap's weekly version. The everyday `dm-tiles` cache is trimmed to the newest 1,500 tiles.
- `scripts/build_loops.py`: route builder, Python 3.12 **standard library only**. TomTom Routing + Search Along Route; OpenStreetMap Overpass for scenery.
- `scripts/construction.py`: road works along each route from TomTom traffic incidents. The deploy Action runs it on every push and four times a day, straight into the published site (`data/construction.json`, gitignored, so localhost has none); the published file is also its memory, works staying 3 days after they were last listed; `js/construction.js` words the note on a drive's page.
- `scripts/discover_roads.py`: road discovery (taste-model Phase 1), run by hand, not in the build. OSM roads for a `--bbox=w,s,e,n` → sections between junctions, scored for curves, woods (ESA WorldCover tree cover, range-read from its COGs on S3; OSM woods fallback) and hills → `discovery/` (map, GeoJSON, list; gitignored). Caches Overpass tiles, terrain and tree-cover tiles in `.cache/discover/`.
- `scripts/audit_loops.py`: drive audit, run by hand. Cuts each built route into sections by road, scores them with the discovery scoring (plus a subdivision-streets penalty), flags weak ones and suggests nearby swaps with via points → `discovery/audit.md`, `.html`, `.json`. Shares `.cache/discover/`.
- `scripts/ratings.py` + `data/ratings.json`: the owner's section ratings (taste-model Phase 2). The app's Rate the roads page (`js/ratings.js`) exports a file for `ratings.py import`; Claude also adds entries from a chat (`ratings.py add/list/check`); see "How to rate after a drive" in `docs/taste-model.md`.
- `data/loops.json`: loop and stretch definitions (start, via, end, flags; `dayTrip` and `routeType: fastest` for long day trips, see SETUP.md). A drive far from home for when the owner stays there gets `"area": "<town, ST>"` (shown at any distance, see SETUP.md). Trip plans for the owner go in `docs/trips/<date or name>.md`. **Every day trip also gets a `schedule` in `loops.json`**: `[["7:30 am", "Leave home, full tank"], ...]`, the plan's "The day" table in short plain rows (fuel stops, start, each stop, end, sunset if it matters, home). The app shows it as "Suggested day" on the drive's page. Keep it in step with the plan whenever times change (after a rebuild, too). `data/routes/<id>.json` (+ `<id>-rev.json` for stretches): built routes. Don't hand-edit routes; edit `loops.json` and let the build run.
- `.github/workflows/build-and-deploy.yml`: on every push to `main`, runs `build_loops.py --pending`, commits `data/` ("Build routes [skip ci]") and deploys GitHub Pages. Secrets: `TOMTOM_KEY`, `DRIVE_MODE_HOME`.
- `docs/SETUP.md`: how the builder works in detail (U-turn rule, jogs, stretches, keep/cut flags). `README.md`: recruiter-facing overview; keep it in that voice.

## Commands
- Python tests: `python -m unittest discover tests`
- JS tests: `node --test tests/*.test.mjs`
- Local app: `.claude/launch.json` config `drive-mode` (python http.server on 8765). The browser caches hard: `fetch(f, {cache: 'reload'})` the changed files before reloading. The service worker only registers on https, so localhost has none.
- Preview a drive: `#/drive/<id>[/rev]/sim` (15× speed, `SIM_X` in app.js).

## Rules that have bitten us
- Bump `BUILD_VERSION` in build_loops.py when route logic changes (for a drive's Curves bump `CURVES_VERSION` instead), or `--pending` won't rebuild existing routes. A full rebuild costs ~100–150 TomTom requests (free tier: 2,500/day).
- Bump `VERSION` in `sw.js` when app files change.
- Write files with LF line endings. Rewrite `loops.json` as `json.dumps(doc, indent=1, ensure_ascii=False) + "\n"` or the diff explodes.
- Never send the owner's home location (or anything derived from it) to an outside service, and don't write it into files or chat. It lives only in `DRIVE_MODE_HOME` (GitHub secret, and a Windows user variable on the owner's PC); examples and tests use downtown Dallas. Approach times come from the build (run in Actions with the secret). One exception, agreed by the owner (Dec 2026): the app on their phone sends its current position to routing.openstreetmap.de once per drive started away from the start (`js/lead.js`). Nothing else may; test it with made-up positions.
- Locally, TomTom has no key (it's only in GitHub). Python HTTPS to Overpass fails locally (certificate); `curl` works. OSRM is reachable only from the in-app browser.
- `gh` is at `/c/Program Files/GitHub CLI/gh.exe`.

## Route quality, as built today
- **Curves (1–5):** `bends()` splits the road into bends over 60 m chords, sharp junction corners masked; `bend_totals()` counts only bends within `SEQUENCE_GAP_M` (300 m) of another; `TWISTY_STEPS` (20, 35, 50, 80) deg/mi: the plain scale for one road or section (discovery, ratings, the out-and-back rules).
- **A drive's Curves** uses `drive_curves()` instead, with its own `DRIVE_STEPS` (20, 30, 40, 55): bends in town don't count but town miles do, no mile adds more than `MILE_CAP_DEG` (120), an out-and-back's bends count once, bends on campground roads (`camp_spans()`, numbered highways exempt) count a quarter. It also sets `curvyMi` for the card. Bump `CURVES_VERSION`, not `BUILD_VERSION`, to re-score: `fill_curves()` works from the saved routes (`town` and `camps` in the route file), no rerouting.
- **No U-turns / jogs:** `uturns()` finds out-and-backs (`find_spurs`, pieces merged), TomTom U-turn steps and jogs (route leaves a road and rejoins it); `_uturn_moves` moves the stop to blame, keeps curvy or scenic out-and-backs; `avoid_uturns` reroutes up to 3 times. Per-loop `keepOutAndBack` / `cutOutAndBack` in `loops.json` override.

## Working with the owner
- They test on an iPhone, mostly in the installed home-screen app.
- Create PRs when asked; **merge only when they say so** for that PR.
- They like recommendations with the reasoning, not long option lists; plain driver-friendly wording in the app.
